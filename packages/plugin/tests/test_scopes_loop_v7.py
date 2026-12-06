"""v7.0 scope isolation, immutable vision_anchor, DAG dependencies, Tier A/B/C loop,
auto verifier spawn, FAIL -> retry -> 2-Fail Freeze, ephemeral recycling, durable kanban,
and dual-homed Manager scope resolution.
"""

from __future__ import annotations

import json
import sqlite3
from unittest.mock import patch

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


def test_nested_scope_isolation_and_immutable_vision_anchor(env):
    _, conn = env
    root = "sw_iso_01"
    s_parent = bus.scope_open(
        conn, root_swarm_id=root, owner_session="coord_0", tier="B", vision_anchor="Parent Goal", scope_id="sc_parent"
    )
    s_child_a = bus.scope_open(
        conn,
        root_swarm_id=root,
        parent_scope_id="sc_parent",
        owner_session="mgr_a",
        tier="B",
        vision_anchor="Subgoal A",
        scope_id="sc_a",
    )
    s_child_b = bus.scope_open(
        conn,
        root_swarm_id=root,
        parent_scope_id="sc_parent",
        owner_session="mgr_b",
        tier="B",
        vision_anchor="Subgoal B",
        scope_id="sc_b",
    )
    assert s_parent["vision_anchor_json"] == "Parent Goal"
    assert s_child_a["scope_path"] != s_child_b["scope_path"]

    # Attempt re-open / mutation of existing scope keeps original vision_anchor (INSERT OR IGNORE)
    bus.scope_open(
        conn, root_swarm_id=root, owner_session="evil", tier="B", vision_anchor="Mutated!", scope_id="sc_parent"
    )
    sc_now = bus.scope_get(conn, "sc_parent")
    assert sc_now["vision_anchor_json"] == "Parent Goal"
    assert sc_now["owner_session"] == "coord_0"

    # Cross-scope mail, artifacts, verdicts must NOT leak
    bus.roster_upsert(conn, "sc_a", "worker_a", role_name="coder-a", role_profile="coder", parent_session="mgr_a")
    bus.roster_upsert(conn, "sc_b", "worker_b", role_name="coder-b", role_profile="coder", parent_session="mgr_b")
    bus.post_msg(conn, "sc_a", "mgr_a", "manager-a", "steer", "secret A", to_session="worker_a")
    bus.post_msg(conn, "sc_b", "mgr_b", "manager-b", "steer", "secret B", to_session="worker_b")

    inbox_a = bus.inbox_bounded(conn, "sc_a", "worker_a")
    inbox_b = bus.inbox_bounded(conn, "sc_b", "worker_b")
    assert len(inbox_a["messages"]) == 1 and "secret A" in inbox_a["messages"][0]["body"]
    assert len(inbox_b["messages"]) == 1 and "secret B" in inbox_b["messages"][0]["body"]

    step_a = bus.step_create(conn, "sc_a", name="step-a", role_profile="coder")
    bus.artifact_add(conn, "sc_a", "worker_a", "a.py", type_value="delta", body="diff A", step_id=step_a)
    assert bus.artifact_list(conn, "sc_b") == []


def test_depends_on_and_step_claim_cas(env):
    _, conn = env
    root = "sw_dep_01"
    sc = bus.scope_open(conn, root_swarm_id=root, owner_session="coord", tier="A", vision_anchor="DAG", scope_id="sc_dag")
    sid = sc["scope_id"]
    s1 = bus.step_create(conn, sid, name="base-step", role_profile="coder", lane_key="base")
    s2 = bus.step_create(conn, sid, name="downstream-step", role_profile="coder", depends_on=[s1], lane_key="down")

    ready = bus.step_ready(conn, sid)
    assert [r["step_id"] for r in ready] == [s1]

    # Downstream step stays blocked until s1 finishes; claiming s1 works, then s2 unlocks
    bus.roster_upsert(conn, sid, "w1", role_name="base", role_profile="coder", parent_session="coord")
    bus.roster_upsert(conn, sid, "w2", role_name="down", role_profile="coder", parent_session="coord")

    claimed_1 = bus.step_claim_cas(conn, sid, "w1", role_name="base", lane_key="base")
    assert claimed_1 is not None and claimed_1["step_id"] == s1
    # While s1 is active (not done), s2 cannot be claimed
    assert bus.step_claim_cas(conn, sid, "w2", role_name="down", lane_key="down") is None

    # Complete s1 -> s2 becomes ready
    bus.step_submit(conn, sid, s1, "w1", "done", summary="base ready", files_changed=["base.py"])
    ready2 = bus.step_ready(conn, sid)
    assert [r["step_id"] for r in ready2] == [s2]

    claimed_2 = bus.step_claim_cas(conn, sid, "w2", role_name="down", lane_key="down")
    assert claimed_2 is not None and claimed_2["step_id"] == s2


def test_tier_b_requires_verdict_fail_retry_and_two_fail_freeze(env):
    _, conn = env
    root = "sw_loop_01"
    sc = bus.scope_open(conn, root_swarm_id=root, owner_session="coord", tier="B", vision_anchor="Build", scope_id="sc_b")
    sid = sc["scope_id"]
    bus.roster_upsert(conn, sid, "coord", role_name="coordinator", role_profile="coordinator", parent_session="coord")
    bus.roster_upsert(conn, sid, "c1", role_name="lane-1", role_profile="coder", parent_session="coord")
    bus.roster_upsert(conn, sid, "v1", role_name="verifier-1", role_profile="verifier", parent_session="coord")

    step_id = bus.step_create(
        conn, sid, name="lane-1", role_profile="coder", max_attempts=2, requires_verdict=1, lane_key="lane-1"
    )
    bus.step_claim_cas(conn, sid, "c1", role_name="lane-1", lane_key="lane-1")

    # Attempt 1: coder records passing evidence + submits delta -> status='waiting'
    bus.evidence_record(conn, sid, step_id, 1, "c1", "pytest -q", 0, git_tree_sha="tree1")
    sub = bus.step_submit(conn, sid, step_id, "c1", "done", summary="implemented", files_changed=["app.py"], git_tree_sha="tree1")
    assert sub["status"] == "waiting"

    # Attempt 1: verifier spawn check via on_step_completed (with mocked spawn_step)
    spawned = []
    with patch.object(loop_driver, "spawn_step", side_effect=lambda ctx, c, scid, stid, **kw: spawned.append(stid) or {"ok": True, "step_id": stid}):
        res = loop_driver.on_step_completed(None, conn, sid, step_id)
    assert res["action"] in ("spawned_verifier", "verifier_spawned") or spawned, f"Expected verifier spawn, got {res}"

    # Create explicit verifier step (work_packet carries verify_of_step/verify_of_attempt) & test FAIL verdict via hive_submit
    v1_step = bus.step_create(
        conn,
        sid,
        name=f"verify-{step_id}-a1",
        role_profile="verifier",
        lane_key=f"verify-{step_id}-a1",
        work_packet={"verify_of_step": step_id, "verify_of_attempt": 1},
    )
    bus.step_claim_cas(conn, sid, "v1", role_name=f"verify-{step_id}-a1", lane_key=f"verify-{step_id}-a1")
    out_v = json.loads(
        tools.hive_submit(
            {
                "scope_id": sid,
                "step_id": v1_step,
                "status": "failed",
                "summary": "FAIL: missing edge test",
                "verdict": "FAIL",
                "evidence_refs": ["pytest -q"],
            },
            session_id="v1",
        )
    )
    assert out_v.get("ok") is True

    # Bug regression check (#47 item 3): verifier step itself completed its review -> status='done', NO delta artifact from verifier
    v_row = conn.execute("SELECT status FROM steps WHERE step_id=?", (v1_step,)).fetchone()
    assert v_row["status"] == "done"
    v_deltas = conn.execute("SELECT COUNT(*) FROM artifacts WHERE scope_id=? AND step_id=? AND type='delta'", (sid, v1_step)).fetchone()[0]
    assert v_deltas == 0

    # on_step_completed already auto-retried step_id -> attempt=2 on verifier FAIL!
    st_after = conn.execute("SELECT status, attempt, child_session FROM steps WHERE step_id=?", (step_id,)).fetchone()
    assert st_after["status"] == "pending"
    assert st_after["attempt"] == 2
    assert (st_after["child_session"] or "") == ""

    # Fresh coder c2 claims attempt 2 and fails again -> 2-Fail Freeze!
    bus.roster_upsert(conn, sid, "c2", role_name="lane-1-retry", role_profile="coder", parent_session="coord")
    bus.step_claim_cas(conn, sid, "c2", role_name="lane-1-retry", lane_key="lane-1")
    r2 = bus.step_retry_or_freeze(conn, sid, step_id, reason="attempt 2 failed")
    assert r2["action"] == "freeze"
    st_frozen = conn.execute("SELECT status, escalation_json FROM steps WHERE step_id=?", (step_id,)).fetchone()
    assert st_frozen["status"] == "waiting"
    assert "attempt 2 failed" in (st_frozen["escalation_json"] or "")


def test_attempt_2_pass_allows_clean_scope_close_and_digest(env):
    _, conn = env
    root = "sw_close_01"
    sc = bus.scope_open(conn, root_swarm_id=root, owner_session="coord", tier="B", vision_anchor="Ship", scope_id="sc_close")
    sid = sc["scope_id"]
    bus.roster_upsert(conn, sid, "coord", role_name="coordinator", role_profile="coordinator", parent_session="coord")
    bus.roster_upsert(conn, sid, "c1", role_name="c1", role_profile="coder", parent_session="coord")
    bus.roster_upsert(conn, sid, "c2", role_name="c2", role_profile="coder", parent_session="coord")
    bus.roster_upsert(conn, sid, "v1", role_name="v1", role_profile="verifier", parent_session="coord")
    bus.roster_upsert(conn, sid, "v2", role_name="v2", role_profile="verifier", parent_session="coord")

    step_id = bus.step_create(conn, sid, name="api", role_profile="coder", max_attempts=2, requires_verdict=1, lane_key="api")
    bus.step_claim_cas(conn, sid, "c1", role_name="c1", lane_key="api")
    bus.evidence_record(conn, sid, step_id, 1, "c1", "pytest", 0, git_tree_sha="t1")
    bus.step_submit(conn, sid, step_id, "c1", "done", summary="a1", files_changed=["x.py"], git_tree_sha="t1")

    v1_step = bus.step_create(
        conn,
        sid,
        name=f"verify-{step_id}-a1",
        role_profile="verifier",
        lane_key=f"verify-{step_id}-a1",
        work_packet={"verify_of_step": step_id, "verify_of_attempt": 1},
    )
    bus.step_claim_cas(conn, sid, "v1", role_name="v1", lane_key=f"verify-{step_id}-a1")
    res_v1 = json.loads(
        tools.hive_submit(
            {
                "scope_id": sid,
                "step_id": v1_step,
                "status": "done",
                "summary": "FAIL on a1",
                "verdict": "FAIL",
            },
            session_id="v1",
        )
    )
    assert res_v1["ok"] is True
    # hive_submit(FAIL) already triggered on_step_completed -> auto-retry to attempt 2
    assert conn.execute("SELECT attempt, status FROM steps WHERE step_id=?", (step_id,)).fetchone()["attempt"] == 2

    # Attempt 2 succeeds + PASS verdict
    bus.step_claim_cas(conn, sid, "c2", role_name="c2", lane_key="api")
    bus.evidence_record(conn, sid, step_id, 2, "c2", "pytest", 0, git_tree_sha="t2")
    bus.step_submit(conn, sid, step_id, "c2", "done", summary="a2", files_changed=["x.py"], git_tree_sha="t2")
    v2_step = bus.step_create(
        conn,
        sid,
        name=f"verify-{step_id}-a2",
        role_profile="verifier",
        lane_key=f"verify-{step_id}-a2",
        work_packet={"verify_of_step": step_id, "verify_of_attempt": 2},
    )
    bus.step_claim_cas(conn, sid, "v2", role_name="v2", lane_key=f"verify-{step_id}-a2")
    res_v2 = json.loads(
        tools.hive_submit(
            {
                "scope_id": sid,
                "step_id": v2_step,
                "status": "done",
                "summary": "PASS on a2",
                "verdict": "PASS",
            },
            session_id="v2",
        )
    )
    assert res_v2["ok"] is True

    # on_step_completed auto-queued refinery-integrate after all deltas passed verification
    ref_step = conn.execute("SELECT step_id FROM steps WHERE scope_id=? AND name='refinery-integrate'", (sid,)).fetchone()
    if ref_step is not None:
        bus.roster_upsert(conn, sid, "ref_1", role_name="refinery-1", role_profile="refinery", parent_session="coord")
        bus.step_claim_cas(conn, sid, "ref_1", role_name="refinery-1", lane_key="refinery")
        bus.step_mark_done(conn, sid, ref_step["step_id"], status="done")

    closed = bus.scope_close(conn, sid, "coord", summary="All green")
    assert closed["ok"] is True
    assert bus.scope_get(conn, sid)["closed_ts"] is not None
    # Digest artifact written into scope
    digests = [a for a in bus.artifact_list(conn, sid) if a["type"] in ("digest", "scope_digest")]
    assert digests or closed.get("digest"), "scope_close should emit a scope digest"


def test_tier_a_and_durable_kanban_fallback(env):
    _, conn = env
    root = "sw_tiera"
    sc = bus.scope_open(conn, root_swarm_id=root, owner_session="coord", tier="A", vision_anchor="Fast", scope_id="sc_a")
    sid = sc["scope_id"]
    bus.roster_upsert(conn, sid, "w1", role_name="w1", role_profile="coder", parent_session="coord")
    s1 = bus.step_create(conn, sid, name="quick", role_profile="coder", requires_verdict=0)
    bus.step_claim_cas(conn, sid, "w1", role_name="w1")
    out = bus.step_submit(conn, sid, s1, "w1", "done", summary="done", files_changed=[])
    assert out["status"] == "done"

    # Tier A does not require verifier spawn
    res = loop_driver.on_step_completed(None, conn, sid, s1)
    assert res["action"] != "spawned_verifier"

    # Durable kanban fallback: step_create with durable=True -> wake_member / ready kanban
    out_spawn = json.loads(
        tools.hive_spawn(
            {"scope_id": sid, "name": "lane-k", "role_profile": "coder", "goal": "Pick up later", "durable": True},
            session_id="coord",
        )
    )
    assert out_spawn["ok"] is True
    assert out_spawn.get("mode") == "launch_spec"
    assert len(bus.step_ready(conn, sid)) >= 1


def test_ephemeral_leaf_recycled_on_subagent_stop_and_dual_homed_manager_resolution(env):
    _, conn = env
    root = "sw_dual_01"
    bus.scope_open(conn, root_swarm_id=root, owner_session="primary", tier="B", vision_anchor="Top", scope_id="sc_p")
    bus.scope_open(
        conn, root_swarm_id=root, parent_scope_id="sc_p", owner_session="mgr_1", tier="B", vision_anchor="Sub", scope_id="sc_c"
    )
    # Manager is a roster member in P and owner_session of C
    bus.roster_upsert(conn, "sc_p", "mgr_1", role_name="manager-1", role_profile="manager", parent_session="primary")

    # Default (worker view) resolves P; prefer_owned=True (manager view) resolves C
    assert bus.scope_of_session(conn, "mgr_1") == "sc_p"
    assert bus.scope_of_session(conn, "mgr_1", prefer_owned=True) == "sc_c"

    # Management tool hive_spawn without explicit scope_id from mgr_1 targets sc_c!
    sp = json.loads(
        tools.hive_spawn(
            {"name": "leaf-in-c", "role_profile": "coder", "goal": "Do C work", "durable": True},
            session_id="mgr_1",
        )
    )
    assert sp["scope_id"] == "sc_c"

    # hive_scope(plan) merges steps into existing plan_json without wiping existing goal/threads
    conn.execute("UPDATE scopes SET plan_json=? WHERE scope_id=?", (json.dumps({"goal": "Keep me", "threads": ["t1"]}), "sc_c"))
    conn.commit()
    tools.hive_scope(
        {"action": "plan", "scope_id": "sc_c", "steps": [{"name": "step-x", "role_profile": "coder"}]},
        session_id="mgr_1",
    )
    plan_after = json.loads(bus.scope_get(conn, "sc_c")["plan_json"])
    assert plan_after["goal"] == "Keep me"
    assert plan_after["threads"] == ["t1"]
    assert len(plan_after["steps"]) == 1

    # Ephemeral leaf retirement on subagent_stop
    bus.roster_upsert(
        conn, "sc_c", "ephem_leaf", role_name="e1", role_profile="coder", parent_session="mgr_1", ephemeral=1
    )
    st_e = bus.step_create(conn, "sc_c", name="e-step", role_profile="coder")
    bus.step_claim_cas(conn, "sc_c", "ephem_leaf", role_name="e1")
    bus.step_submit(conn, "sc_c", st_e, "ephem_leaf", "done", summary="finished")
    init._on_subagent_stop(parent_session_id="mgr_1", child_session_id="ephem_leaf", child_role="e1", child_status="completed")
    r_row = conn.execute("SELECT state, stopped_ts FROM roster WHERE scope_id='sc_c' AND child_session='ephem_leaf'").fetchone()
    assert r_row["state"] == "retired" and r_row["stopped_ts"] is not None
