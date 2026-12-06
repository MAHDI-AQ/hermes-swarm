"""v7.0 scope isolation, immutable vision_anchor, DAG dependencies, Tier A/B/C loop,
auto verifier spawn, FAIL -> retry -> 2-Fail Freeze, ephemeral recycling, durable kanban,
and dual-homed Manager scope resolution.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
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
    assert out_spawn.get("mode") == "spec_only"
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
        tools.hive_submit({"scope_id": sid, "step_id": v2, "status": "done", "summary": "PASS", "verdict": "PASS"}, session_id="v_ok")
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
    # Case A: Tier B concurrent completion -> exactly 1 refinery-integrate step
    sc_b = bus.scope_open(conn, root_swarm_id="sw_def5_b", owner_session="coord", tier="B", vision_anchor="RaceB", scope_id="sc_race_b")
    sid_b = sc_b["scope_id"]
    bus.roster_upsert(conn, sid_b, "w1", role_name="w1", role_profile="coder", parent_session="coord")
    bus.roster_upsert(conn, sid_b, "v1", role_name="v1", role_profile="verifier", parent_session="coord")
    st_b = bus.step_create(conn, sid_b, name="lane-1", role_profile="coder", requires_verdict=1)
    bus.step_claim_cas(conn, sid_b, "w1", role_name="w1")
    bus.evidence_record(conn, sid_b, st_b, 1, "w1", "pytest", 0, git_tree_sha="tb")
    bus.step_submit(conn, sid_b, st_b, "w1", "done", summary="done", files_changed=["b.py"], git_tree_sha="tb")
    v1_b = bus.step_create(
        conn, sid_b, name=f"verify-{st_b}-a1", role_profile="verifier", lane_key=f"verify-{st_b}-a1",
        work_packet={"verify_of_step": st_b, "target_step_id": st_b, "verify_of_attempt": 1},
    )
    bus.step_claim_cas(conn, sid_b, "v1", role_name="v1", lane_key=f"verify-{st_b}-a1")
    bus.verdict_record(conn, sid_b, st_b, 1, "v1", "PASS", "good")
    bus.step_mark_done(conn, sid_b, v1_b, status="done")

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
        actions_b = [f.result(timeout=15) for f in [pool.submit(race_call, sid_b, v1_b, b1) for _ in range(6)]]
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
