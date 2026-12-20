"""v7.0 scope isolation, immutable vision_anchor, DAG dependencies, Tier A/B/C loop,
auto verifier spawn, FAIL -> retry -> 2-Fail Freeze, ephemeral recycling, durable kanban,
and dual-homed Manager scope resolution.
"""

from __future__ import annotations

import json
import sqlite3
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from _kit import find_hermes_agent_dir, load

bus = load("bus")
tools = load("tools")
loop_driver = load("loop_driver")
init = load("__init__")


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    tools.set_ctx(None)
    init._PLUGIN_CTX = None
    conn = bus.connect(db)
    yield db, conn
    tools.set_ctx(None)
    init._PLUGIN_CTX = None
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

    # P0-2: hive_submit only records verdict + marks verifier done; wave advances on subagent_stop / on_step_completed
    v_row = conn.execute("SELECT status FROM steps WHERE step_id=?", (v1_step,)).fetchone()
    assert v_row["status"] == "done"
    v_deltas = conn.execute("SELECT COUNT(*) FROM artifacts WHERE scope_id=? AND step_id=? AND type='delta'", (sid, v1_step)).fetchone()[0]
    assert v_deltas == 0
    assert conn.execute("SELECT attempt FROM steps WHERE step_id=?", (step_id,)).fetchone()["attempt"] == 1

    loop_driver.on_step_completed(None, conn, sid, v1_step)

    # on_step_completed auto-retried step_id -> attempt=2 on verifier FAIL!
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
    loop_driver.on_step_completed(None, conn, sid, v1_step)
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
                "evidence": "pytest passed",
                "summary": "PASS on a2",
                "verdict": "PASS",
            },
            session_id="v2",
        )
    )
    assert res_v2["ok"] is True
    # Wave 29.1: verifier PASS + satisfied plan/ledger closes verified via Python baton.
    comp_res = loop_driver.on_step_completed(None, conn, sid, v2_step)
    assert comp_res["action"] == "baton_verified_close"
    assert comp_res["closed"] is True and comp_res["verified"] is True
    assert bus.scope_get(conn, sid)["state"] == "closed"

    closed = bus.scope_close(conn, sid, "coord", summary="All green")
    assert closed["ok"] is True
    assert bus.scope_get(conn, sid)["closed_ts"] is not None
    # Digest artifact written into scope
    digests = [a for a in bus.artifact_list(conn, sid) if a["type"] in ("digest", "scope_digest")]
    assert digests or closed.get("digest"), "scope_close should emit a scope digest"


def test_tier_a_and_durable_kanban_fallback(env):
    _, conn = env
    root = "sw_tiera"
    sc = bus.scope_open(conn, root_swarm_id=root, owner_session="primary", tier="A", vision_anchor="Fast", scope_id="sc_a")
    sid = sc["scope_id"]
    bus.roster_upsert(conn, sid, "coord", role_name="coordinator", role_profile="coordinator", parent_session="primary")
    bus.roster_upsert(conn, sid, "w1", role_name="w1", role_profile="coder", parent_session="coord")
    s1 = bus.step_create(conn, sid, name="quick", role_profile="coder", requires_verdict=0)
    s_keep_open = bus.step_create(conn, sid, name="lane-pending", role_profile="coder", requires_verdict=0)
    bus.step_claim_cas(conn, sid, "w1", role_name="w1", lane_key="quick")
    out = bus.step_submit(conn, sid, s1, "w1", "done", summary="done", files_changed=[])
    assert out["status"] == "done"

    # Tier A does not require verifier spawn (and sibling s_keep_open keeps scope open)
    res = loop_driver.on_step_completed(None, conn, sid, s1)
    assert res["action"] != "spawned_verifier"

    # Offline/unit-test spec_only fallback when ctx=None (#77 Defect #3)
    out_spawn = json.loads(
        tools.hive_spawn(
            {"scope_id": sid, "step_id": s_keep_open, "name": "lane-k", "role_profile": "coder", "goal": "Pick up later", "durable": True},
            session_id="coord",
        )
    )
    assert out_spawn["ok"] is True
    assert "mode" not in out_spawn and out_spawn.get("status") == "planned" and out_spawn.get("launched") is False
    assert len(bus.step_ready(conn, sid)) >= 1


def test_ephemeral_leaf_recycled_on_subagent_stop_and_dual_homed_manager_resolution(env):
    _, conn = env
    root = "sw_dual_01"
    bus.scope_open(conn, root_swarm_id=root, owner_session="primary", tier="B", vision_anchor="Top", scope_id="sc_p")
    bus.scope_open(
        conn, root_swarm_id=root, parent_scope_id="sc_p", owner_session="mgr_1", tier="B", vision_anchor="Sub", scope_id="sc_c"
    )
    # Manager is a roster member in P and owner_session of C
    bus.roster_upsert(conn, "sc_p", "mgr_1", role_name="lead-1", role_profile="lead", parent_session="primary")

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

    # Removed legacy hive_scope(plan) rejects cleanly without touching existing plan_json metadata; step_create adds step-x cleanly
    conn.execute("UPDATE scopes SET plan_json=? WHERE scope_id=?", (json.dumps({"goal": "Keep me", "threads": ["t1"]}), "sc_c"))
    conn.commit()
    plan_rej = json.loads(
        tools.hive_scope(
            {"action": "plan", "scope_id": "sc_c", "steps": [{"name": "step-x", "role_profile": "coder"}]},
            session_id="mgr_1",
        )
    )
    assert plan_rej["ok"] is False
    plan_after = json.loads(bus.scope_get(conn, "sc_c")["plan_json"])
    assert plan_after["goal"] == "Keep me"
    assert plan_after["threads"] == ["t1"]
    bus.step_create(conn, "sc_c", name="step-x", role_profile="coder")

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


def test_defect_1_crashed_coder_retries_then_freezes_and_escalates(env):
    _, conn = env
    root = "sw_def1"
    bus.scope_open(conn, root_swarm_id=root, owner_session="root_sess", tier="B", vision_anchor="Parent", scope_id="sc_p")
    bus.scope_open(
        conn, root_swarm_id=root, parent_scope_id="sc_p", owner_session="mgr_sess", tier="B", vision_anchor="Child", scope_id="sc_c"
    )
    bus.roster_upsert(conn, "sc_c", "c1", role_name="c1", role_profile="coder", parent_session="mgr_sess")
    st_id = bus.step_create(conn, "sc_c", name="worker-lane", role_profile="coder", max_attempts=2)
    bus.step_claim_cas(conn, "sc_c", "c1", role_name="c1")

    injected: list[tuple[str, str]] = []
    launched: list[str] = []

    class Ctx:
        def inject_message(self, content, *, session_key=""):
            injected.append((session_key, content))
            return True

        def dispatch_tool(self, name, args=None):
            launched.append(name)
            return json.dumps({"ok": True, "subagent_id": f"sub_{len(launched)}"})

    # Crash #1 (attempt 1): coder stopped with failed status -> retry (attempt=2) + fresh launch
    bus.step_mark_done(conn, "sc_c", st_id, status="failed")
    r1 = loop_driver.on_step_completed(Ctx(), conn, "sc_c", st_id)
    assert r1["action"] in ("retry", "retried_coder")
    st_row1 = conn.execute("SELECT status, attempt FROM steps WHERE step_id=?", (st_id,)).fetchone()
    assert st_row1["status"] == "pending" and st_row1["attempt"] == 2
    assert launched == ["delegate_task"]

    # Crash #2 (attempt 2): freezes waiting + escalates to parent scope + wakes parent
    bus.roster_upsert(conn, "sc_c", "c2", role_name="c2", role_profile="coder", parent_session="mgr_sess")
    bus.step_claim_cas(conn, "sc_c", "c2", role_name="c2")
    bus.step_mark_done(conn, "sc_c", st_id, status="failed")
    r2 = loop_driver.on_step_completed(Ctx(), conn, "sc_c", st_id)
    assert r2["action"] in ("freeze", "frozen_step", "frozen_escalated") or r2.get("escalated") or r2.get("frozen")
    st_row2 = conn.execute("SELECT status, escalation_json FROM steps WHERE step_id=?", (st_id,)).fetchone()
    assert st_row2["status"] == "waiting"
    esc = json.loads(st_row2["escalation_json"])
    assert esc["state"] == "open" and esc["holder"] == "root_sess"
    assert any(sk == "root_sess" for sk, _ in injected)


def test_defect_2_crashed_verifier_skipped_spawns_replacement_and_allows_scope_close(env):
    _, conn = env
    root = "sw_def2"
    sc = bus.scope_open(conn, root_swarm_id=root, owner_session="coord", tier="B", vision_anchor="V-Crash", scope_id="sc_vcrash")
    sid = sc["scope_id"]
    bus.roster_upsert(conn, sid, "coord", role_name="coordinator", role_profile="coordinator", parent_session="coord")
    bus.roster_upsert(conn, sid, "coder_1", role_name="coder-1", role_profile="coder", parent_session="coord")
    bus.roster_upsert(conn, sid, "v_crash", role_name="v-crash", role_profile="verifier", parent_session="coord")
    bus.roster_upsert(conn, sid, "v_ok", role_name="v-ok", role_profile="verifier", parent_session="coord")

    st_id = bus.step_create(conn, sid, name="feat", role_profile="coder", max_attempts=2, requires_verdict=1, lane_key="feat")
    bus.step_claim_cas(conn, sid, "coder_1", role_name="coder-1", lane_key="feat")
    bus.evidence_record(conn, sid, st_id, 1, "coder_1", "pytest", 0, git_tree_sha="t1")
    bus.step_submit(conn, sid, st_id, "coder_1", "done", summary="implemented", files_changed=["a.py"], git_tree_sha="t1")

    v1 = bus.step_create(
        conn, sid, name=f"verify-{st_id}-a1", role_profile="verifier", lane_key=f"verify-{st_id}-a1",
        work_packet={"verify_of_step": st_id, "target_step_id": st_id, "verify_of_attempt": 1},
    )
    bus.step_claim_cas(conn, sid, "v_crash", role_name="v-crash", lane_key=f"verify-{st_id}-a1")
    bus.step_mark_done(conn, sid, v1, status="failed")

    class Ctx:
        def dispatch_tool(self, name, args=None):
            return json.dumps({"ok": True, "subagent_id": "sub_v_rep"})

    res = loop_driver.on_step_completed(Ctx(), conn, sid, v1)
    assert res["action"] == "replaced_crashed_verifier"
    v2 = res["verifier_step_id"]
    assert conn.execute("SELECT status FROM steps WHERE step_id=?", (v1,)).fetchone()["status"] == "skipped"

    bus.step_claim_cas(conn, sid, "v_ok", role_name="v-ok", subagent_id="sub_v_rep")
    sub_v2 = json.loads(
        tools.hive_submit({"scope_id": sid, "step_id": v2, "status": "done", "evidence": "pytest passed", "summary": "PASS", "verdict": "PASS"}, session_id="v_ok")
    )
    assert sub_v2["ok"] is True

    # Complete auto-queued refinery -> scope_close must succeed without blocked crashed verifier
    ref = conn.execute("SELECT step_id FROM steps WHERE scope_id=? AND role_profile='refinery'", (sid,)).fetchone()
    if ref is not None:
        bus.step_mark_done(conn, sid, ref["step_id"], status="done")
    closed = bus.scope_close(conn, sid, "coord", summary="All verified")
    assert closed["ok"] is True


def test_defect_3_spawn_step_live_ctx_without_launchers_fails_loudly(env):
    _, conn = env
    sc = bus.scope_open(conn, root_swarm_id="sw_def3", owner_session="coord", tier="B", vision_anchor="Loud", scope_id="sc_def3")
    st_id = bus.step_create(conn, sc["scope_id"], name="lonely", role_profile="coder")

    # ctx=None -> ok=True, mode='spec_only'
    spec_res = loop_driver.spawn_step(None, conn, sc["scope_id"], st_id)
    assert spec_res["ok"] is True and spec_res["launched"] is False and spec_res["mode"] == "spec_only"

    # live ctx with no subagent_lifecycle and no dispatch_tool -> ok=False loudly!
    bad_ctx = SimpleNamespace()
    live_res = loop_driver.spawn_step(bad_ctx, conn, sc["scope_id"], st_id)
    assert live_res["ok"] is False and live_res["launched"] is False
    assert "unavailable" in live_res["error"].lower()


def test_defect_4_failed_live_launch_releases_prebound_claims(env, tmp_path):
    _, conn = env
    sc = bus.scope_open(conn, root_swarm_id="sw_def4", owner_session="coord", tier="B", vision_anchor="Claims", scope_id="sc_def4")
    st_id = bus.step_create(conn, sc["scope_id"], name="bounded", role_profile="coder")
    target = str(tmp_path / "critical.py")

    bad_ctx = SimpleNamespace(
        dispatch_tool=lambda name, args=None: json.dumps({"ok": False, "error": "boom"})
    )
    out = loop_driver.spawn_step(bad_ctx, conn, sc["scope_id"], st_id, allowed_paths=[target])
    assert out["ok"] is False and out["launched"] is False
    leaked = conn.execute("SELECT COUNT(*) FROM claims WHERE scope_id=?", (sc["scope_id"],)).fetchone()[0]
    assert leaked == 0, "Failed live launch must immediately release pre-bound step:<id> claims"


def test_defect_5_concurrent_on_step_completed_single_refinery_and_single_digest(env):
    db, conn = env
    # Case A: Tier B multi-mutator (2 coders) concurrent completion -> exactly 1 refinery-integrate step
    sc_b = bus.scope_open(conn, root_swarm_id="sw_def5_b", owner_session="coord", tier="B", vision_anchor="RaceB", scope_id="sc_race_b")
    sid_b = sc_b["scope_id"]
    bus.roster_upsert(conn, sid_b, "w1", role_name="w1", role_profile="coder", parent_session="coord")
    bus.roster_upsert(conn, sid_b, "w2", role_name="w2", role_profile="coder", parent_session="coord")
    bus.roster_upsert(conn, sid_b, "v1", role_name="v1", role_profile="verifier", parent_session="coord")
    st_b1 = bus.step_create(conn, sid_b, name="lane-1", role_profile="coder", requires_verdict=1)
    bus.step_claim_cas(conn, sid_b, "w1", role_name="w1")
    bus.evidence_record(conn, sid_b, st_b1, 1, "w1", "pytest", 0, git_tree_sha="tb1")
    bus.step_submit(conn, sid_b, st_b1, "w1", "done", summary="done 1", files_changed=["shared.py"], git_tree_sha="tb1")

    st_b2 = bus.step_create(conn, sid_b, name="lane-2", role_profile="coder", requires_verdict=1)
    bus.step_claim_cas(conn, sid_b, "w2", role_name="w2")
    bus.evidence_record(conn, sid_b, st_b2, 1, "w2", "pytest", 0, git_tree_sha="tb2")
    bus.step_submit(conn, sid_b, st_b2, "w2", "done", summary="done 2", files_changed=["shared.py"], git_tree_sha="tb2")

    v1_b = bus.step_create(
        conn, sid_b, name=f"verify-{st_b1}-a1", role_profile="verifier", lane_key=f"verify-{st_b1}-a1",
        work_packet={"verify_of_step": st_b1, "target_step_id": st_b1, "verify_of_attempt": 1},
    )
    bus.step_claim_cas(conn, sid_b, "v1", role_name="v1", lane_key=f"verify-{st_b1}-a1")
    bus.verdict_record(conn, sid_b, st_b1, 1, "v1", "PASS", "good 1")
    bus.step_mark_done(conn, sid_b, v1_b, status="done")

    v2_b = bus.step_create(
        conn, sid_b, name=f"verify-{st_b2}-a1", role_profile="verifier", lane_key=f"verify-{st_b2}-a1",
        work_packet={"verify_of_step": st_b2, "target_step_id": st_b2, "verify_of_attempt": 1},
    )
    bus.roster_upsert(conn, sid_b, "v2", role_name="v2", role_profile="verifier", parent_session="coord")
    bus.step_claim_cas(conn, sid_b, "v2", role_name="v2", lane_key=f"verify-{st_b2}-a1")
    bus.verdict_record(conn, sid_b, st_b2, 1, "v2", "PASS", "good 2")
    bus.step_mark_done(conn, sid_b, v2_b, status="done")

    # Case B: Tier A concurrent completion -> exactly 1 scope_digest artifact
    sc_a = bus.scope_open(conn, root_swarm_id="sw_def5_a", owner_session="coord", tier="A", vision_anchor="RaceA", scope_id="sc_race_a")
    sid_a = sc_a["scope_id"]
    bus.roster_upsert(conn, sid_a, "wa", role_name="wa", role_profile="coder", parent_session="coord")
    st_a = bus.step_create(conn, sid_a, name="lane-a", role_profile="coder", requires_verdict=0)
    bus.step_claim_cas(conn, sid_a, "wa", role_name="wa")
    bus.step_submit(conn, sid_a, st_a, "wa", "done", summary="done", files_changed=[])
    bus.close_pooled(db)

    def race_call(scope_id: str, step_id: int, barrier: threading.Barrier) -> str:
        c = bus.connect(db)
        try:
            barrier.wait(timeout=10)
            res = loop_driver.on_step_completed(None, c, scope_id, step_id)
            return str(res.get("action") or "")
        finally:
            bus.close_pooled(db)

    b1 = threading.Barrier(6)
    with ThreadPoolExecutor(max_workers=6) as pool:
        actions_b = [f.result(timeout=15) for f in [pool.submit(race_call, sid_b, v2_b, b1) for _ in range(6)]]
    assert actions_b.count("spawned_refinery") == 1

    b2 = threading.Barrier(6)
    with ThreadPoolExecutor(max_workers=6) as pool:
        actions_a = [f.result(timeout=15) for f in [pool.submit(race_call, sid_a, st_a, b2) for _ in range(6)]]
    assert actions_a.count("scope_digest_ready") == 1

    c_chk = bus.connect(db)
    try:
        ref_cnt = c_chk.execute("SELECT COUNT(*) FROM steps WHERE scope_id=? AND role_profile='refinery'", (sid_b,)).fetchone()[0]
        dig_cnt = c_chk.execute("SELECT COUNT(*) FROM artifacts WHERE scope_id=? AND type='scope_digest'", (sid_a,)).fetchone()[0]
        assert ref_cnt == 1
        assert dig_cnt == 1
    finally:
        bus.close_pooled(db)


def test_p0_1_p0_2_suppress_post_tool_call_reset_and_bind_scope_owner_on_subagent_stop(env, monkeypatch):
    _, conn = env
    hermes_dir = find_hermes_agent_dir()
    if hermes_dir is not None and hermes_dir.exists() and str(hermes_dir) not in sys.path:
        sys.path.insert(0, str(hermes_dir))
    try:
        from tools.calls import _post_tool_call_hook_suppressed, suppress_post_tool_call_hook
        from agent.daemon_pool import DaemonThreadPoolExecutor
        from agent.subagent_lifecycle import bind_subagent_parent, get_active_subagent_parent
    except ImportError:
        pytest.skip("hermes-agent checkout not available")

    root = "sw_p0_12"
    sc = bus.scope_open(conn, root_swarm_id=root, owner_session="root_chat", tier="B", vision_anchor="Wave", scope_id="sc_p0")
    sid = sc["scope_id"]
    bus.roster_upsert(conn, sid, "c1", role_name="c1", role_profile="coder", parent_session="root_chat")
    st1 = bus.step_create(conn, sid, name="coder-1", role_profile="coder", requires_verdict=1)
    bus.step_claim_cas(conn, sid, "c1", role_name="c1")

    observed_suppressed_in_child: list[bool] = []
    observed_parents_in_child: list[object] = []

    class RootAgent:
        _delegate_depth = 0
        persistence = object()

    class LeafAgent:
        _delegate_depth = 1
        persistence = object()

    root_agent = RootAgent()
    leaf_agent = LeafAgent()

    class FakeLifecycle:
        def __init__(self):
            self._ex = DaemonThreadPoolExecutor(max_workers=2, thread_name_prefix="test-sub")

        def launch(self, req):
            def _run():
                observed_suppressed_in_child.append(_post_tool_call_hook_suppressed.get())
                observed_parents_in_child.append(get_active_subagent_parent())
            self._ex.submit(_run).result(timeout=5)
            return {"subagent_id": "sa_async_1", "status": "running"}

    injected: list[tuple[str, str]] = []
    ctx = SimpleNamespace(
        subagent_lifecycle=FakeLifecycle(),
        inject_message=lambda msg, session_key="": injected.append((session_key, msg)) or True,
    )
    tools.set_ctx(ctx)
    init._PLUGIN_CTX = ctx

    # Capture depth-0 root_agent during root hive_scope
    with bind_subagent_parent(root_agent):
        loop_driver.remember_scope_owner(root)

    # Inside leaf tool call (suppressed post_tool_call + leaf active parent):
    # hive_submit MUST NOT launch children synchronously!
    bus.evidence_record(conn, sid, st1, 1, "c1", "pytest", 0, git_tree_sha="sha1")
    with suppress_post_tool_call_hook(True), bind_subagent_parent(leaf_agent):
        sub_out = json.loads(
            tools.hive_submit(
                {"scope_id": sid, "step_id": st1, "status": "done", "summary": "done", "files_changed": ["a.py"]},
                session_id="c1",
            )
        )
        assert sub_out["ok"] is True
        assert conn.execute("SELECT COUNT(*) FROM steps WHERE scope_id=? AND role_profile='verifier'", (sid,)).fetchone()[0] == 0

        # _on_subagent_stop after leaf teardown launches verifier with root_agent bound & hook unsuppressed!
        init._on_subagent_stop(parent_session_id="root_chat", child_session_id="c1", child_role="c1", child_status="completed")

    assert observed_suppressed_in_child == [False], "spawn_step must reset suppress_post_tool_call_hook(False)!"
    assert observed_parents_in_child == [root_agent], "verifier launch must bind alive depth-0 root_agent, not dying leaf!"
    assert conn.execute("SELECT COUNT(*) FROM steps WHERE scope_id=? AND role_profile='verifier'", (sid,)).fetchone()[0] == 1

    # When root_agent is closed (persistence=None), bind_scope_owner yields None and dead-root wake falls back to inject_message
    root_agent.persistence = None
    with loop_driver.bind_scope_owner(root) as bound:
        assert bound is None


def test_p0_3_subagent_stop_marks_unsubmitted_active_step_failed_before_loop(env):
    _, conn = env
    root = "sw_p0_3"
    sc = bus.scope_open(conn, root_swarm_id=root, owner_session="coord", tier="B", vision_anchor="Crash", scope_id="sc_crash")
    sid = sc["scope_id"]
    bus.roster_upsert(conn, sid, "c1", role_name="c1", role_profile="coder", parent_session="coord")
    st_id = bus.step_create(conn, sid, name="crash-lane", role_profile="coder", max_attempts=2)
    bus.step_claim_cas(conn, sid, "c1", role_name="c1")

    # Child exits with status='completed' WITHOUT calling hive_submit while step is still 'active'
    init._on_subagent_stop(parent_session_id="coord", child_session_id="c1", child_role="c1", child_status="completed")
    st_row = conn.execute("SELECT status, attempt FROM steps WHERE step_id=?", (st_id,)).fetchone()
    assert st_row["attempt"] == 2 and st_row["status"] == "pending"

    # Attempt 2 crashes with child_status='error' -> 2-Fail Freeze!
    bus.roster_upsert(conn, sid, "c2", role_name="c2", role_profile="coder", parent_session="coord")
    bus.step_claim_cas(conn, sid, "c2", role_name="c2")
    init._on_subagent_stop(parent_session_id="coord", child_session_id="c2", child_role="c2", child_status="error")
    st_row2 = conn.execute("SELECT status, escalation_json FROM steps WHERE step_id=?", (st_id,)).fetchone()
    assert st_row2["status"] == "waiting"
    assert json.loads(st_row2["escalation_json"])["state"] == "open"


def test_p1_1_p1_2_tier_b_requires_verdict_default_and_glob_prefix_claims(env, tmp_path):
    _, conn = env
    sc = bus.scope_open(conn, root_swarm_id="sw_p1_12", owner_session="primary", tier="B", vision_anchor="Defaults", scope_id="sc_def")
    sid = sc["scope_id"]
    bus.roster_upsert(conn, sid, "coord", role_name="coordinator", role_profile="coordinator", parent_session="primary")

    # P1-1 (v12): hive_spawn / step_create default requires_verdict=0 unless explicitly opted in
    sp_def = json.loads(tools.hive_spawn({"scope_id": sid, "name": "default-coder", "role": "coder", "brief": "Default coder"}, session_id="coord"))
    sp_ver = json.loads(tools.hive_spawn({"scope_id": sid, "name": "explicit-verdict", "role": "coder", "brief": "Explicit verdict", "requires_verdict": True}, session_id="coord"))
    assert sp_def["ok"] is True and sp_ver["ok"] is True
    rows = {r["name"]: r["requires_verdict"] for r in conn.execute("SELECT name, requires_verdict FROM steps WHERE scope_id=?", (sid,)).fetchall()}
    assert rows["default-coder"] == 0
    assert rows["explicit-verdict"] == 1

    # P1-1 + P1-2 (v7.1): hive_spawn defaults requires_verdict=0, ephemeral=0 and pre-binds concrete prefix before '**' glob
    glob_path = str(tmp_path / "wave-1" / "**")
    sp = json.loads(
        tools.hive_spawn(
            {
                "scope_id": sid,
                "name": "glob-coder",
                "role_profile": "coder",
                "goal": "Edit inside wave-1",
                "allowed_paths": [glob_path],
            },
            session_id="coord",
        )
    )
    assert sp["ok"] is True
    st_glob = conn.execute("SELECT requires_verdict FROM steps WHERE step_id=?", (sp["step_id"],)).fetchone()
    assert st_glob["requires_verdict"] == 0
    claims = bus.open_claims(conn, sid)
    expected_prefix = bus.normalize_claim_item(str(tmp_path / "wave-1"))
    assert any(c["item"].lower() == expected_prefix.lower() for c in claims)


def test_p1_3_refinery_skip_single_coder_clean_cmd_and_crash_recovery(env):
    _, conn = env
    # 1. Single-coder scope skips refinery -> ScopeDigest directly
    anchor = {"goal": "Build", "acceptance": "Check that all functions behave nicely"}
    bus.scope_open(conn, root_swarm_id="sw_p1_3a", owner_session="coord", tier="B", vision_anchor=anchor, scope_id="sc_single")
    bus.roster_upsert(conn, "sc_single", "w1", role_name="w1", role_profile="coder", parent_session="coord")
    bus.roster_upsert(conn, "sc_single", "v1", role_name="v1", role_profile="verifier", parent_session="coord")
    s1 = bus.step_create(conn, "sc_single", name="c1", role_profile="coder", requires_verdict=1, evidence_cmd="pytest -q")
    bus.step_claim_cas(conn, "sc_single", "w1", role_name="w1")
    bus.evidence_record(conn, "sc_single", s1, 1, "w1", "pytest -q", 0, git_tree_sha="t1")
    bus.step_submit(conn, "sc_single", s1, "w1", "done", summary="ok", files_changed=["a.py"], git_tree_sha="t1")
    vs1 = bus.step_create(
        conn, "sc_single", name="v-s1", role_profile="verifier", lane_key="v-s1",
        work_packet={"verify_of_step": s1, "target_step_id": s1, "verify_of_attempt": 1},
    )
    bus.step_claim_cas(conn, "sc_single", "v1", role_name="v1", lane_key="v-s1")
    bus.verdict_record(conn, "sc_single", s1, 1, "v1", "PASS", "ok")
    bus.step_mark_done(conn, "sc_single", vs1, status="done")
    res_single = loop_driver.on_step_completed(None, conn, "sc_single", vs1)
    # Wave 29.1: single-coder verifier PASS closes verified through the Python baton engine.
    assert res_single["action"] == "baton_verified_close"
    assert res_single["verified"] is True

    # 2. Multi-mutator overlapping-file scope triggers refinery with shell cmd (NOT prose vision_anchor.acceptance), and recovers if refinery crashes
    bus.scope_open(conn, root_swarm_id="sw_p1_3b", owner_session="coord", tier="B", vision_anchor=anchor, scope_id="sc_multi")
    last_vs = 0
    for idx in (1, 2):
        bus.roster_upsert(conn, "sc_multi", f"w{idx}", role_name=f"w{idx}", role_profile="coder", parent_session="coord")
        bus.roster_upsert(conn, "sc_multi", f"v{idx}", role_name=f"v{idx}", role_profile="verifier", parent_session="coord")
        st = bus.step_create(conn, "sc_multi", name=f"c{idx}", role_profile="coder", requires_verdict=1, evidence_cmd="pytest -q")
        bus.step_claim_cas(conn, "sc_multi", f"w{idx}", role_name=f"w{idx}")
        bus.evidence_record(conn, "sc_multi", st, 1, f"w{idx}", "pytest -q", 0, git_tree_sha=f"t{idx}")
        bus.step_submit(conn, "sc_multi", st, f"w{idx}", "done", summary="ok", files_changed=["shared.py"], git_tree_sha=f"t{idx}")
        vs = bus.step_create(
            conn, "sc_multi", name=f"v-c{idx}", role_profile="verifier", lane_key=f"v-c{idx}",
            work_packet={"verify_of_step": st, "target_step_id": st, "verify_of_attempt": 1},
        )
        bus.step_claim_cas(conn, "sc_multi", f"v{idx}", role_name=f"v{idx}", lane_key=f"v-c{idx}")
        bus.verdict_record(conn, "sc_multi", st, 1, f"v{idx}", "PASS", "ok")
        bus.step_mark_done(conn, "sc_multi", vs, status="done")
        last_vs = vs

    res_multi = loop_driver.on_step_completed(None, conn, "sc_multi", last_vs)
    assert res_multi["action"] == "spawned_refinery"
    ref_id = res_multi["refinery_step_id"]
    ref_row = conn.execute("SELECT evidence_cmd FROM steps WHERE step_id=?", (ref_id,)).fetchone()
    assert "functions behave nicely" not in (ref_row["evidence_cmd"] or "")
    assert "pytest -q" in (ref_row["evidence_cmd"] or "")

    # Crash refinery -> retries cleanly!
    bus.step_mark_done(conn, "sc_multi", ref_id, status="failed")
    ref_retry = loop_driver.on_step_completed(None, conn, "sc_multi", ref_id)
    assert ref_retry["action"] == "retried_coder"
    assert conn.execute("SELECT attempt, status FROM steps WHERE step_id=?", (ref_id,)).fetchone()["attempt"] == 2


def test_p1_5_hive_wake_wait_returns_on_step_completion(env):
    db, conn = env
    sc = bus.scope_open(conn, root_swarm_id="sw_wait", owner_session="coord", tier="A", vision_anchor="Wait", scope_id="sc_wait")
    sid = sc["scope_id"]
    bus.roster_upsert(conn, sid, "w1", role_name="w1", role_profile="coder", parent_session="coord")
    st_id = bus.step_create(conn, sid, name="slow-step", role_profile="coder")
    bus.step_claim_cas(conn, sid, "w1", role_name="w1")

    def _finish_soon():
        time.sleep(0.35)
        c2 = bus.connect(db)
        try:
            bus.step_submit(c2, sid, st_id, "w1", "done", summary="finished")
        finally:
            bus.close_pooled(db)

    t = threading.Thread(target=_finish_soon, daemon=True)
    t.start()
    out = json.loads(tools.hive_wake({"scope_id": sid, "target": str(st_id), "action": "wait", "timeout_s": 5}, session_id="coord"))
    t.join(timeout=3)
    assert out["ok"] is True
    assert out["action"] == "wait"
    assert out["timed_out"] is False
    assert any(s["step_id"] == st_id and s["status"] == "done" for s in out["steps"])


def test_wave3_scope_close_releases_claims_and_claim_digest_checks_gates(env):
    _, conn = env
    root = "sw_w3_close"
    bus.scope_open(conn, root_swarm_id=root, owner_session="coord", tier="A", vision_anchor="Close", scope_id=root)
    bus.roster_upsert(conn, root, "w1", role_name="w1", role_profile="coder", parent_session="coord")
    st = bus.step_create(conn, root, name="work", role_profile="coder", evidence_cmd="pytest -q")
    bus.step_claim_cas(conn, root, "w1", role_name="w1")
    bus.claim_upsert(conn, root, "src/locked.py", "w1", ttl=600)
    assert len(bus.open_claims(conn, root)) == 1

    # Step finished WITHOUT passing evidence -> scope_claim_digest refuses 'closing'
    bus.step_submit(conn, root, st, "w1", "done", summary="no tests yet")
    assert bus.gate_eval(conn, root, st)["ok"] is False
    assert bus.scope_claim_digest(conn, root) is False
    assert bus.scope_get(conn, root)["state"] == "open"

    # Record valid evidence -> digest succeeds while keeping scope 'open' -> scope_close releases all claims
    bus.evidence_record(conn, root, st, 1, "w1", "pytest -q", 0, git_tree_sha="")
    assert bus.gate_eval(conn, root, st)["ok"] is True
    assert bus.scope_claim_digest(conn, root) is True
    assert bus.scope_claim_digest(conn, root) is False
    assert bus.scope_get(conn, root)["state"] == "open"
    closed = bus.scope_close(conn, root, "coord", summary="Done")
    assert closed["ok"] is True
    assert conn.execute("SELECT COUNT(*) FROM claims WHERE scope_id=?", (root,)).fetchone()[0] == 0


def test_wave3_multi_wave_closing_to_open_reopen_and_closed_refusal(env):
    _, conn = env
    root = "sw_w3_multi"
    bus.scope_open(conn, root_swarm_id=root, owner_session="root_own", tier="A", vision_anchor="Root", scope_id=root)
    child = bus.scope_open(
        conn, root_swarm_id=root, parent_scope_id=root, owner_session="cto", tier="A", vision_anchor="Child", scope_id=f"{root}:child1"
    )
    csid = child["scope_id"]
    bus.roster_upsert(conn, csid, "w1", role_name="w1", role_profile="coder", parent_session="cto")
    st1 = bus.step_create(conn, csid, name="wave1", role_profile="coder")
    bus.step_claim_cas(conn, csid, "w1", role_name="w1")
    bus.step_submit(conn, csid, st1, "w1", "done", summary="w1 ok")

    # Wave 1 completes -> child stays 'open' and emits scope_digest in parent once per wave
    d1 = loop_driver.on_step_completed(None, conn, csid, st1)
    assert d1["action"] == "scope_digest_ready"
    assert bus.scope_get(conn, csid)["state"] == "open"
    assert loop_driver.on_step_completed(None, conn, csid, st1)["action"] == "noop"

    # Wave 2: spawn_step still reopens legacy 'closing' -> 'open' cleanly
    st2 = loop_driver._create_step(conn, csid, name="wave2", role_profile="documenter", objective="Write docs")
    assert bus.scope_get(conn, csid)["state"] == "open"
    conn.execute("UPDATE scopes SET state='closing' WHERE scope_id=?", (csid,))
    conn.commit()
    sp2 = loop_driver.spawn_step(None, conn, csid, st2)
    assert sp2["ok"] is True
    assert bus.scope_get(conn, csid)["state"] == "open"

    # Wave 2 completes -> scope_claim_digest succeeds again even with existing scope_digest in parent!
    bus.roster_upsert(conn, csid, "d1", role_name="d1", role_profile="documenter", parent_session="cto")
    bus.step_claim_cas(conn, csid, "d1", role_name="d1", step_id=st2)
    bus.step_submit(conn, csid, st2, "d1", "done", summary="w2 docs ok")
    d2 = loop_driver.on_step_completed(None, conn, csid, st2)
    assert d2["action"] == "scope_digest_ready"

    # Permanently closed scope still refuses spawn_step
    assert bus.scope_close(conn, csid, "cto", summary="Final")["ok"] is True
    st_after = bus.step_create(conn, csid, name="too-late", role_profile="coder")
    sp_closed = loop_driver.spawn_step(None, conn, csid, st_after)
    assert sp_closed["ok"] is False and "closed" in sp_closed["error"].lower()


def test_wave3_tier_c_cross_scope_colon_id_binding_under_bound_root(env):
    _, conn = env
    hermes_dir = find_hermes_agent_dir()
    if hermes_dir is not None and hermes_dir.exists() and str(hermes_dir) not in sys.path:
        sys.path.insert(0, str(hermes_dir))
    try:
        from agent.subagent_lifecycle import bind_subagent_parent
    except ImportError:
        pytest.skip("hermes-agent checkout not available")

    root = "sw_tierc_root"
    bus.scope_open(conn, root_swarm_id=root, owner_session="root_session", tier="C", vision_anchor="Primary", scope_id=root)
    child = bus.scope_open(
        conn, root_swarm_id=root, parent_scope_id=root, owner_session="coord_session", tier="B", vision_anchor="Coordinator", scope_id=f"{root}:abcd1234"
    )
    csid = child["scope_id"]
    assert ":" in csid

    # Root also has a pending step so naive fallback would steal root_scope!
    root_step = bus.step_create(conn, root, name="root-pending", role_profile="coder")
    child_step = bus.step_create(
        conn, csid, name="child-lane", role_profile="coder",
        work_packet={"objective": "Build module"},
    )

    class RootAgent:
        _delegate_depth = 0
        persistence = object()

    captured_reqs: list[object] = []

    class FakeLifecycle:
        def launch(self, req):
            captured_reqs.append(req)
            return {"subagent_id": "sa_tierc_1", "status": "running"}

    root_ag = RootAgent()
    ctx = SimpleNamespace(subagent_lifecycle=FakeLifecycle())
    with bind_subagent_parent(root_ag):
        loop_driver.remember_scope_owner(root)

    with loop_driver.bind_scope_owner(root) as bound_root:
        assert bound_root is root_ag
        sp = loop_driver.spawn_step(ctx, conn, csid, child_step)
    assert sp["ok"] is True and sp["launched"] is True, sp
    assert len(captured_reqs) == 1
    req = captured_reqs[0]
    assert req.goal.startswith(f"[{csid}#{child_step}] ")

    # _on_subagent_start arrives with parent_session_id = root_session (owning root_scope) and tagged goal -> binds exact (csid, child_step)
    init._on_subagent_start(
        parent_session_id="root_session",
        child_session_id="child_leaf_99",
        child_subagent_id="sa_tierc_1",
        child_role="child-lane",
        child_goal=req.goal,
    )
    c_row = conn.execute("SELECT status, child_session FROM steps WHERE scope_id=? AND step_id=?", (csid, child_step)).fetchone()
    r_row = conn.execute("SELECT status, child_session FROM steps WHERE scope_id=? AND step_id=?", (root, root_step)).fetchone()
    assert c_row["status"] == "active" and c_row["child_session"] == "child_leaf_99"
    assert r_row["status"] == "pending" and not r_row["child_session"]
    assert conn.execute("SELECT COUNT(*) FROM roster WHERE scope_id=? AND child_session='child_leaf_99'", (csid,)).fetchone()[0] == 1


def test_wave3_wake_member_wait_transitions_and_bound_parent_actions(env):
    db, conn = env
    hermes_dir = find_hermes_agent_dir()
    if hermes_dir is not None and hermes_dir.exists() and str(hermes_dir) not in sys.path:
        sys.path.insert(0, str(hermes_dir))
    try:
        from agent.subagent_lifecycle import bind_subagent_parent, get_active_subagent_parent
    except ImportError:
        pytest.skip("hermes-agent checkout not available")

    root = "sw_w3_wake"
    bus.scope_open(conn, root_swarm_id=root, owner_session="root_own", tier="B", vision_anchor="Wake", scope_id=root)
    bus.roster_upsert(conn, root, "w1", subagent_id="sa_w1", role_name="w1", role_profile="coder", parent_session="root_own", state="idle")
    st = bus.step_create(
        conn, root, name="w1-step", role_profile="coder",
        work_packet={"_handle": {"subagent_id": "sa_w1", "parent_session_id": "root_own"}},
    )
    bus.step_claim_cas(conn, root, "w1", subagent_id="sa_w1", role_name="w1")
    # Put step in 'waiting' (e.g. awaiting auto-verifier) and close db handle before thread race
    conn.execute("UPDATE steps SET status='waiting' WHERE scope_id=? AND step_id=?", (root, st))
    conn.commit()

    # 1. action='wait' target='*' must NOT return immediately while step is 'waiting'; wakes when waiting -> done!
    def _complete_after_delay():
        time.sleep(0.5)
        c2 = bus.connect(db)
        try:
            c2.execute("UPDATE steps SET status='done' WHERE scope_id=? AND step_id=?", (root, st))
            c2.commit()
        finally:
            bus.close_pooled(db)

    t0 = time.monotonic()
    th = threading.Thread(target=_complete_after_delay, daemon=True)
    th.start()
    w_res = loop_driver.wake_member(None, conn, root, "*", "wait", timeout_s=4)
    elapsed = time.monotonic() - t0
    th.join(timeout=3)
    assert w_res["ok"] is True and w_res["timed_out"] is False
    assert elapsed >= 0.35, f"wait returned prematurely on 'waiting' step ({elapsed:.3f}s)"

    # 2. continue, steer, cancel, retire bind root parent from depth > 0, and failed continue keeps roster 'idle'
    class RootAgent:
        _delegate_depth = 0
        persistence = object()

    class Depth1Agent:
        _delegate_depth = 1
        persistence = object()

    root_ag = RootAgent()
    d1_ag = Depth1Agent()
    bound_parents: list[tuple[str, object]] = []

    class FakeLifecycle:
        def steer(self, handle, msg):
            bound_parents.append(("steer", get_active_subagent_parent()))
            return True

        def cancel(self, handle, reason=""):
            bound_parents.append(("cancel", get_active_subagent_parent()))
            return SimpleNamespace(accepted=True)

    def _fail_dispatch(tool, args):
        bound_parents.append(("continue", get_active_subagent_parent()))
        return json.dumps({"ok": False, "error": "delegate failed"})

    ctx = SimpleNamespace(subagent_lifecycle=FakeLifecycle(), dispatch_tool=_fail_dispatch)
    with bind_subagent_parent(root_ag):
        loop_driver.remember_scope_owner(root)

    with bind_subagent_parent(d1_ag):
        res_cont = loop_driver.wake_member(ctx, conn, root, "w1", "continue", "resume")
        assert res_cont["ok"] is False
        assert conn.execute("SELECT state FROM roster WHERE scope_id=? AND child_session='w1'", (root,)).fetchone()["state"] == "idle"

        res_steer = loop_driver.wake_member(ctx, conn, root, "w1", "steer", "focus")
        assert res_steer["ok"] is True
        res_cancel = loop_driver.wake_member(ctx, conn, root, "w1", "cancel", "stop")
        assert res_cancel["ok"] is True
        res_retire = loop_driver.wake_member(ctx, conn, root, "w1", "retire", "done")
        assert res_retire["ok"] is True

    assert len(bound_parents) == 4
    assert all(p is root_ag for _, p in bound_parents), f"Expected all actions bound to root_ag: {bound_parents}"


def test_briefer_auto_context_pack_and_child_scope_inheritance(env):
    _, conn = env
    root = "sw_briefer_ctx"
    bus.scope_open(conn, root_swarm_id=root, owner_session="primary", tier="C", vision_anchor="Build app", scope_id=root)
    bus.roster_upsert(conn, root, "br_1", role_name="env-briefer", role_profile="briefer", parent_session="primary")
    br_step = bus.step_create(conn, root, name="env-briefer", role_profile="briefer")
    bus.step_claim_cas(conn, root, "br_1", role_name="env-briefer", step_id=br_step)

    # Briefer submits -> type='context_pack' (brief:env-briefer), passes gate_eval, NOT counted as mutator delta
    sub = json.loads(
        tools.hive_submit(
            {"scope_id": root, "step_id": br_step, "status": "done", "summary": "Layout: src/db.py uses SQLite WAL."},
            session_id="br_1",
        )
    )
    assert sub["ok"] is True
    arts = bus.artifact_list(conn, root)
    assert len(arts) == 1
    assert arts[0]["type"] == "context_pack"
    assert arts[0]["name"] == "brief:env-briefer"
    assert bus.gate_eval(conn, root, br_step)["ok"] is True
    assert bus.scope_claim_refinery(conn, root) is None

    # Same-scope coder packet inherits the briefer's shared context notes
    c_root_step = bus.step_create(conn, root, name="storage-engineer", role_profile="coder", work_packet={"objective": "Implement db"})
    pkt_same = loop_driver.compile_work_packet(conn, root, c_root_step)
    assert "Shared notes:" in pkt_same and "SQLite WAL" in pkt_same

    # Child-scope worker ALSO inherits parent_scope_id's notes when < 3 local context_packs exist!
    child = bus.scope_open(
        conn, root_swarm_id=root, parent_scope_id=root, owner_session="lead_1", tier="B", vision_anchor="Child", scope_id=f"{root}:team1"
    )
    c_child_step = bus.step_create(conn, child["scope_id"], name="cli-developer", role_profile="coder", work_packet={"objective": "Build CLI"})
    pkt_child = loop_driver.compile_work_packet(conn, child["scope_id"], c_child_step)
    assert "Shared notes:" in pkt_child and "SQLite WAL" in pkt_child


def test_domain_role_aliases_and_custom_task_fitted_names(env):
    _, conn = env
    sc = bus.scope_open(conn, root_swarm_id="sw_aliases", owner_session="primary", tier="B", vision_anchor="Aliases", scope_id="sc_al")
    sid = sc["scope_id"]

    # Scoped writers vs read-only-by-default roles
    for alias in ("architect", "strategist", "librarian"):
        prof = loop_driver.get_role_profile(alias, strict=True)
        assert prof.name == alias and prof.allow_write is True
    for alias in ("researcher", "inspector", "scout"):
        prof = loop_driver.get_role_profile(alias, strict=True)
        assert prof.name == "researcher" and prof.allow_write is False

    # Write-scoped coders
    for alias in ("engineer", "developer", "builder"):
        prof = loop_driver.get_role_profile(alias, strict=True)
        assert prof.name == "coder" and prof.allow_write is True

    assert loop_driver.get_role_profile("writer", strict=True).name == "documenter"
    assert loop_driver.get_role_profile("tester", strict=True).name == "verifier"
    assert loop_driver.get_role_profile("reviewer", strict=True).name == "verifier"
    assert loop_driver.get_role_profile("curator", strict=True).name == "librarian"
    # Compatibility orchestration aliases (CEO/CTO purged in v8)
    assert loop_driver.get_role_profile("orchestrator", strict=True).name == "coordinator"
    assert loop_driver.get_role_profile("manager", strict=True).name == "coordinator"
    assert loop_driver.get_role_profile("supervisor", strict=True).name == "lead"
    assert loop_driver.get_role_profile("domain-lead", strict=True).name == "lead"
    assert loop_driver.get_role_profile("sub-lead", strict=True).name == "lead"
    with pytest.raises(ValueError):
        loop_driver.get_role_profile("cto", strict=True)

    # Root Primary cannot bypass @coordinator; @coordinator preserves custom task-fitted names
    direct_rej = json.loads(
        tools.hive_spawn(
            {"scope_id": sid, "role_profile": "coder", "name": "rogue-coder", "goal": "No coord"},
            session_id="primary",
        )
    )
    assert direct_rej["ok"] is False and "Spawn @coordinator first" in direct_rej["error"]

    bus.roster_upsert(conn, sid, "coord_al", role_name="coordinator", role_profile="coordinator", parent_session="primary")
    for alias, custom_name, expected_prof in (
        ("architect", "sqlite-architect", "architect"),
        ("engineer", "storage-engineer", "coder"),
        ("developer", "cli-developer", "coder"),
    ):
        out = json.loads(
            tools.hive_spawn(
                {"scope_id": sid, "role_profile": alias, "name": custom_name, "goal": f"Handle {custom_name}"},
                session_id="coord_al",
            )
        )
        assert out["ok"] is True
        assert out["role"] == expected_prof
        assert out["name"] == custom_name
        row = conn.execute("SELECT name, role_profile FROM steps WHERE step_id=?", (out["step_id"],)).fetchone()
        assert row["name"] == custom_name and row["role_profile"] == expected_prof


def test_ephemeral_waiting_retire_frees_claims_budget_and_allows_retry_attempt_2(env, tmp_path):
    _, conn = env
    root = "sw_retire_retry"
    bus.scope_open(conn, root_swarm_id=root, owner_session="coord", tier="B", vision_anchor="Retry", max_members=1, scope_id=root)
    target = str(tmp_path / "lane.py")

    # Attempt 1 ephemeral coder claims target, runs tests, submits (step becomes 'waiting')
    bus.roster_upsert(conn, root, "c_att1", role_name="lane", role_profile="coder", parent_session="coord", ephemeral=1)
    st_id = bus.step_create(
        conn, root, name="lane", role_profile="coder", max_attempts=2, requires_verdict=1, lane_key="lane",
        work_packet={"objective": "Implement lane", "allowed_paths": [target]},
    )
    bus.step_claim_cas(conn, root, "c_att1", role_name="lane", step_id=st_id)
    bus.claim_upsert(conn, root, target, "c_att1", ttl=600)
    bus.evidence_record(conn, root, st_id, 1, "c_att1", "pytest -q", 0, git_tree_sha="t1")
    sub = bus.step_submit(conn, root, st_id, "c_att1", "done", summary="v1", files_changed=[target], git_tree_sha="t1")
    assert sub["status"] == "waiting"

    # Departed ephemeral=1 coder in status='waiting' releases claims AND retires, freeing tree_live budget while keeping step='waiting'
    init._on_subagent_stop(parent_session_id="coord", child_session_id="c_att1", child_role="lane", child_status="completed")
    assert conn.execute("SELECT COUNT(*) FROM claims WHERE scope_id=?", (root,)).fetchone()[0] == 0
    assert conn.execute("SELECT state FROM roster WHERE scope_id=? AND child_session='c_att1'", (root,)).fetchone()["state"] == "retired"
    assert conn.execute("SELECT status FROM steps WHERE step_id=?", (st_id,)).fetchone()["status"] == "waiting"
    assert bus.budget_check(conn, root, root)["allowed"] is True

    # Now verify _retry_or_freeze_coder also cleanly handles cases where attempt-1 holder still held claims
    bus.roster_upsert(conn, root, "v1", role_name="verifier-1", role_profile="verifier", parent_session="coord", ephemeral=1)
    v1_step = bus.step_create(
        conn, root, name=f"verify-{st_id}-a1", role_profile="verifier", lane_key=f"verify-{st_id}-a1",
        work_packet={"verify_of_step": st_id, "target_step_id": st_id, "verify_of_attempt": 1},
    )
    bus.step_claim_cas(conn, root, "v1", role_name="verifier-1", step_id=v1_step)
    bus.verdict_record(conn, root, st_id, 1, "v1", "FAIL", "Edge case missed")
    bus.step_mark_done(conn, root, v1_step, status="done")

    # Simulate stale claim still on c_att1 and retire v1 so 1-member budget slot is free; on_step_completed clears claims & spawns attempt=2 ok=True!
    bus.claim_upsert(conn, root, target, "c_att1", ttl=600)
    bus.roster_retire(conn, root, "v1", fail_waiting=False)
    ctx = SimpleNamespace(dispatch_tool=lambda name, args=None: json.dumps({"ok": True, "subagent_id": "sub_att2"}))
    retry_res = loop_driver.on_step_completed(ctx, conn, root, v1_step)
    assert retry_res["action"] == "retried_coder"
    assert retry_res["spawn"]["ok"] is True, retry_res
    assert retry_res["spawn"]["launched"] is True
    assert conn.execute("SELECT attempt FROM steps WHERE step_id=?", (st_id,)).fetchone()["attempt"] == 2


def test_failed_hive_spawn_cleans_up_pending_step_and_cancel_marks_skipped(env, tmp_path):
    _, conn = env
    sc = bus.scope_open(conn, root_swarm_id="sw_zombie", owner_session="primary", tier="B", vision_anchor="No zombies", scope_id="sc_z")
    sid = sc["scope_id"]
    bus.roster_upsert(conn, sid, "coord", role_name="coordinator", role_profile="coordinator", parent_session="primary")
    bus.roster_upsert(conn, sid, "holder", role_name="holder", role_profile="coder", parent_session="coord")
    locked = str(tmp_path / "locked.py")
    bus.claim_upsert(conn, sid, locked, "holder", ttl=600)

    # 1. Failed hive_spawn (claim conflict + unmet deps) cleans up its freshly created pending step
    before_cnt = conn.execute("SELECT COUNT(*) FROM steps WHERE scope_id=?", (sid,)).fetchone()[0]
    sp_fail = json.loads(
        tools.hive_spawn(
            {"scope_id": sid, "name": "conflict-lane", "role_profile": "coder", "goal": "Conflict", "allowed_paths": [locked]},
            session_id="coord",
        )
    )
    assert sp_fail["ok"] is False
    assert sp_fail.get("cleaned_up_step") is True
    assert conn.execute("SELECT COUNT(*) FROM steps WHERE scope_id=?", (sid,)).fetchone()[0] == before_cnt

    # 2. Existing pending step can be cancelled cleanly -> 'skipped' + claims freed
    pend_id = bus.step_create(conn, sid, name="obsolete", role_profile="coder")
    pend_row = conn.execute("SELECT step_id FROM steps WHERE scope_id=? AND name='obsolete'", (sid,)).fetchone()
    assert pend_row is not None and int(pend_row["step_id"]) == pend_id
    bus.claim_upsert(conn, sid, str(tmp_path / "obsolete.py"), f"step:{pend_id}", ttl=600)

    cancel_out = json.loads(tools.hive_wake({"scope_id": sid, "target": str(pend_id), "action": "cancel", "message": "superseded"}, session_id="coord"))
    assert cancel_out["ok"] is True
    assert cancel_out["cancelled"] is True
    assert conn.execute("SELECT status FROM steps WHERE step_id=?", (pend_id,)).fetchone()["status"] == "cancelled"
    assert conn.execute("SELECT COUNT(*) FROM claims WHERE scope_id=? AND holder_session=?", (sid, f"step:{pend_id}")).fetchone()[0] == 0
