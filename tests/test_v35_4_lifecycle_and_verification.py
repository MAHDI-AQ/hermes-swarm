"""v0.35.4 Lane 3 tests: seat retirement authority & orphaned-step guard,
@coordinator step_control authority, truthful close verification, and domain-neutral
launch role normalization (P0-3).

Hermetic tests using ``tmp_path`` only (EL-15 / EL-20 safe).
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest

from _kit import load

bus = load("bus")
tools = load("tools")
board_state = load("board_state")
t_scope = load("_tools.scope")
t_lifecycle = load("_tools.scope_lifecycle")
init = load("__init__")


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    home = tmp_path / "hermes_home"
    home.mkdir(parents=True, exist_ok=True)
    proj = tmp_path / "workspace"
    proj.mkdir(parents=True, exist_ok=True)
    db = home / "plugin-data" / "hermes-swarm" / "state" / "swarm_bus.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_SWARM_DB_PATH", str(db))
    monkeypatch.setenv("SWARM_WORKSPACE_ROOT", str(proj))
    monkeypatch.delenv("HERMES_SWARM_OPT_IN", raising=False)
    monkeypatch.setattr(tools, "_db_path", lambda: str(db))
    conn = bus.connect(str(db))
    yield {"home": home, "proj": proj, "db": db, "conn": conn}
    conn.close()
    bus.close_pooled(str(db))
    init._PLUGIN_CTX = None


def _setup_team(env: dict[str, Any], sid: str = "sw-v354") -> dict[str, Any]:
    conn = env["conn"]
    bus.scope_open(
        conn,
        root_swarm_id=sid,
        owner_session="sess_primary",
        vision_anchor={"goal": "Build and verify deliverables"},
        loop_spec={"project_root": str(env["proj"])},
    )
    bus.roster_upsert(conn, sid, "sess_coord", role_name="coordinator", role_profile="coordinator", parent_session="sess_primary", state="waiting")
    bus.roster_upsert(conn, sid, "sess_coder", role_name="coder", role_profile="coder", parent_session="sess_coord", state="waiting")
    bus.roster_upsert(conn, sid, "sess_integrator", role_name="integrator", role_profile="refinery", parent_session="sess_coord", state="waiting")
    bus.roster_upsert(conn, sid, "sess_researcher", role_name="researcher", role_profile="researcher", parent_session="sess_coord", state="waiting")
    bus.roster_upsert(conn, sid, "sess_writer", role_name="writer", role_profile="documenter", parent_session="sess_coord", state="waiting")
    bus.roster_upsert(conn, sid, "sess_critic", role_name="critic", role_profile="critic", parent_session="sess_coord", state="waiting")
    conn.commit()
    return {"scope_id": sid, "conn": conn}


def _freeze_step(conn: Any, sid: str, step_id: int, child_session: str, *, reason: str = "pass-1 timeout") -> int:
    conn.execute(
        "UPDATE steps SET status='active', attempt=2, max_attempts=2, child_session=? WHERE scope_id=? AND step_id=?",
        (child_session, sid, step_id),
    )
    conn.commit()
    res = bus.step_retry_or_freeze(conn, sid, step_id, reason=reason)
    assert res["ok"] is True and res["action"] == "freeze", res
    return int(res.get("message_id") or 0)


# ── 1. Seat retirement authority & orphaned-step guard ───────────────────────


def test_peer_workers_cannot_retire_sibling_seats_on_any_path(env):
    ctx = _setup_team(env, "sw-retire-auth")
    sid, conn = ctx["scope_id"], ctx["conn"]

    # Peer workers across software, ops, research, and writing domains must all be denied.
    for worker_sess in ("sess_coder", "sess_integrator", "sess_researcher", "sess_writer"):
        r1 = json.loads(
            tools.hive_scope({"action": "retire", "scope_id": sid, "target": "@critic"}, session_id=worker_sess)
        )
        assert r1["ok"] is False and r1["error_code"] == "unauthorized", (worker_sess, r1)

        r2 = json.loads(
            tools.hive_scope(
                {"action": "member_control", "scope_id": sid, "member": "critic", "op": "retire"},
                session_id=worker_sess,
            )
        )
        assert r2["ok"] is False and r2["error_code"] == "unauthorized", (worker_sess, r2)

        r3 = t_lifecycle.retire_lane(conn, sid, "@critic", reason="unauthorized attempt", by_session=worker_sess)
        assert r3["ok"] is False and r3["error_code"] == "unauthorized", (worker_sess, r3)

    # Retired coordinator must also lose retirement authority.
    bus.roster_upsert(conn, sid, "sess_old_coord", role_name="old-coord", role_profile="coordinator", parent_session="sess_primary", state="retired")
    conn.commit()
    r_old = json.loads(
        tools.hive_scope({"action": "retire", "scope_id": sid, "target": "@critic"}, session_id="sess_old_coord")
    )
    assert r_old["ok"] is False and r_old["error_code"] == "unauthorized", r_old

    # Target seat remains intact.
    assert bus.member_row(conn, sid, "sess_critic")["state"] == "waiting"


def test_retire_guards_open_and_frozen_steps_and_force_cleans_up(env):
    ctx = _setup_team(env, "sw-retire-guard")
    sid, conn = ctx["scope_id"], ctx["conn"]

    st_c1 = bus.step_create(conn, sid, "critic-pass1-a", role_profile="critic", lane_key="critic")
    st_c2 = bus.step_create(conn, sid, "critic-pass1-b", role_profile="critic", lane_key="critic")
    msg1 = _freeze_step(conn, sid, st_c1, "sess_critic", reason="frozen pass-1 a")
    msg2 = _freeze_step(conn, sid, st_c2, "sess_critic", reason="frozen pass-1 b")
    bus.claim_upsert(conn, sid, "notes/critic.md", f"step:{st_c1}")
    bus.claim_upsert(conn, sid, "notes/critic_holder.md", "sess_critic")
    conn.commit()

    # Non-forced retire (both action='retire' and member_control op='retire') MUST refuse and name frozen steps.
    refused = json.loads(
        tools.hive_scope({"action": "retire", "scope_id": sid, "target": "@critic"}, session_id="sess_coord")
    )
    assert refused["ok"] is False and refused["error_code"] == "member_has_open_steps", refused
    assert set(refused["open_step_ids"]) == {st_c1, st_c2}, refused
    assert "step_control" in refused["error"]
    assert bus.member_row(conn, sid, "sess_critic")["state"] != "retired"

    refused_mc = json.loads(
        tools.hive_scope(
            {"action": "member_control", "scope_id": sid, "member": "critic", "op": "retire"},
            session_id="sess_coord",
        )
    )
    assert refused_mc["ok"] is False and refused_mc["error_code"] == "member_has_open_steps", refused_mc
    assert set(refused_mc["open_step_ids"]) == {st_c1, st_c2}

    # Forced retire cleanly retires the seat, skips frozen steps, resolves escalations + messages, and releases claims!
    forced = json.loads(
        tools.hive_scope(
            {"action": "retire", "scope_id": sid, "target": "@critic", "force": True, "reason": "superseded by verifier-final"},
            session_id="sess_coord",
        )
    )
    assert forced["ok"] is True and forced["retired"] is True, forced
    assert set(forced.get("transitioned_step_ids") or []) == {st_c1, st_c2}, forced
    assert bus.member_row(conn, sid, "sess_critic")["state"] == "retired"
    for sid_chk, mid_chk in ((st_c1, msg1), (st_c2, msg2)):
        row = bus.step_get(conn, sid, sid_chk)
        assert row["status"] == "skipped", row
        esc = json.loads(row["escalation_json"])
        assert esc["state"] == "resolved", esc
        if mid_chk > 0:
            mrow = conn.execute("SELECT resolved_ts FROM messages WHERE id=?", (mid_chk,)).fetchone()
            assert mrow is not None and mrow["resolved_ts"] is not None
    assert bus.open_claims(conn, sid) == []


def test_roster_retire_fail_waiting_false_cleans_frozen_but_preserves_verdict_waiting(env):
    ctx = _setup_team(env, "sw-retire-fw")
    sid, conn = ctx["scope_id"], ctx["conn"]

    # 1. Frozen critic step -> roster_retire(..., fail_waiting=False) must NOT leave it frozen in limbo.
    st_frozen = bus.step_create(conn, sid, "critic-frozen", role_profile="critic", lane_key="critic")
    _freeze_step(conn, sid, st_frozen, "sess_critic", reason="frozen")
    assert bus.roster_retire(conn, sid, "sess_critic", summary="done", fail_waiting=False) is True
    st_f_after = bus.step_get(conn, sid, st_frozen)
    assert st_f_after["status"] == "skipped", st_f_after
    assert json.loads(st_f_after["escalation_json"])["state"] == "resolved"

    # 2. Writer step that submitted work and is solely awaiting judge verdict (requires_verdict=1)
    # stays waiting under fail_waiting=False (not clobbered).
    st_wait = bus.step_create(conn, sid, "coder-verdict", role_profile="coder", lane_key="coder", requires_verdict=1)
    bus.step_claim_cas(conn, sid, "sess_coder", role_name="coder", lane_key="coder", step_id=st_wait)
    bus.step_submit(conn, sid, st_wait, "sess_coder", status="done", summary="implemented", files_changed=["app.py"])
    assert bus.step_get(conn, sid, st_wait)["status"] == "waiting"
    assert bus.member_open_steps(conn, sid, "sess_coder") == []
    assert bus.roster_retire(conn, sid, "sess_coder", summary="parked after submit", fail_waiting=False) is True
    assert bus.step_get(conn, sid, st_wait)["status"] == "waiting"


def test_member_control_retire_with_force_and_requeue_steps(env):
    ctx = _setup_team(env, "sw-mc-requeue")
    sid, conn = ctx["scope_id"], ctx["conn"]

    st = bus.step_create(conn, sid, "writer-draft", role_profile="documenter", lane_key="writer")
    conn.execute("UPDATE steps SET status='active', child_session='sess_writer' WHERE scope_id=? AND step_id=?", (sid, st))
    conn.commit()
    bus.claim_upsert(conn, sid, "docs/guide.md", f"step:{st}")
    conn.commit()

    mc = json.loads(
        tools.hive_scope(
            {
                "action": "member_control",
                "scope_id": sid,
                "member": "writer",
                "op": "retire",
                "force": True,
                "requeue_steps": True,
                "reason": "reassigning doc draft",
            },
            session_id="sess_coord",
        )
    )
    assert mc["ok"] is True and mc["op"] == "retire", mc
    assert st in (mc.get("transitioned_step_ids") or [])
    assert bus.member_row(conn, sid, "sess_writer")["state"] == "retired"
    st_after = bus.step_get(conn, sid, st)
    assert st_after["status"] == "pending"
    assert st_after["child_session"] is None
    assert bus.open_claims(conn, sid) == []


# ── 2. @coordinator authority on step_control ────────────────────────────────


def test_coordinator_step_control_in_own_scope_and_strict_boundaries(env):
    ctx = _setup_team(env, "sw-sc-own")
    sid, conn = ctx["scope_id"], ctx["conn"]

    # Create a second unrelated scope to prove cross-scope denial.
    bus.scope_open(conn, root_swarm_id="sw-other", owner_session="sess_other_owner", vision_anchor="other")
    st_other = bus.step_create(conn, "sw-other", "other-work", role_profile="coder")
    conn.commit()

    st1 = bus.step_create(conn, sid, "critic-p1", role_profile="critic", lane_key="critic")
    st2 = bus.step_create(conn, sid, "critic-p2", role_profile="critic", lane_key="critic")
    st3 = bus.step_create(conn, sid, "coder-task", role_profile="coder", lane_key="coder")
    msg1 = _freeze_step(conn, sid, st1, "sess_critic", reason="frozen 1")
    msg2 = _freeze_step(conn, sid, st2, "sess_critic", reason="frozen 2")
    _freeze_step(conn, sid, st3, "sess_coder", reason="frozen 3")

    # @coordinator can skip, cancel, unfreeze (-> unblock), requeue (-> reset) on its own scope!
    r_skip = json.loads(
        tools.hive_scope({"action": "step_control", "scope_id": sid, "step_id": st1, "op": "skip", "reason": "superseded"}, session_id="sess_coord")
    )
    assert r_skip["ok"] is True and r_skip["status"] == "skipped", r_skip
    assert json.loads(bus.step_get(conn, sid, st1)["escalation_json"])["state"] == "resolved"
    assert conn.execute("SELECT resolved_ts FROM messages WHERE id=?", (msg1,)).fetchone()["resolved_ts"] is not None

    r_unfreeze = json.loads(
        tools.hive_scope({"action": "step_control", "scope_id": sid, "step_id": st2, "op": "unfreeze"}, session_id="sess_coord")
    )
    assert r_unfreeze["ok"] is True and r_unfreeze["status"] == "pending" and r_unfreeze["op"] == "unblock", r_unfreeze
    assert (bus.step_get(conn, sid, st2).get("escalation_json") or "") == ""
    assert conn.execute("SELECT resolved_ts FROM messages WHERE id=?", (msg2,)).fetchone()["resolved_ts"] is not None

    r_cancel = json.loads(
        tools.hive_scope({"action": "step_control", "scope_id": sid, "step_id": st2, "op": "cancel", "reason": "obsolete"}, session_id="sess_coord")
    )
    assert r_cancel["ok"] is True and r_cancel["status"] == "cancelled", r_cancel

    r_requeue = json.loads(
        tools.hive_scope({"action": "step_control", "scope_id": sid, "step_id": st3, "op": "requeue"}, session_id="sess_coord")
    )
    assert r_requeue["ok"] is True and r_requeue["status"] == "pending" and r_requeue["op"] == "reset" and r_requeue["attempt"] == 0, r_requeue
    assert bus.step_get(conn, sid, st3)["child_session"] is None

    # Peer workers are STILL strictly denied step_control.
    for peer in ("sess_coder", "sess_integrator", "sess_researcher", "sess_critic"):
        denied = json.loads(
            tools.hive_scope({"action": "step_control", "scope_id": sid, "step_id": st3, "op": "skip"}, session_id=peer)
        )
        assert denied["ok"] is False and denied["error_code"] == "unauthorized", (peer, denied)

    # Cross-scope: @coordinator of sw-sc-own CANNOT run step_control on sw-other.
    cross = json.loads(
        tools.hive_scope({"action": "step_control", "scope_id": "sw-other", "step_id": st_other, "op": "skip"}, session_id="sess_coord")
    )
    assert cross["ok"] is False and cross["error_code"] == "unauthorized", cross

    # Budget limits & global config remain STRICTLY Primary-only (denied to @coordinator).
    for pri_only in (
        {"action": "set_limits", "scope_id": sid, "max_tokens": 50000},
        {"action": "unfreeze", "scope_id": sid},
        {"action": "config", "scope_id": sid, "op": "set", "key": "proactive_suggestions", "value": "smart"},
    ):
        denied_coord = json.loads(tools.hive_scope(pri_only, session_id="sess_coord"))
        assert denied_coord["ok"] is False and denied_coord["error_code"] == "unauthorized", (pri_only, denied_coord)


# ── 3. scopes.verified truthiness on close (replay + fail-closed) ────────────


def _setup_verified_deliverables(conn: Any, sid: str, proj: Path) -> tuple[int, int]:
    bus.scope_open(
        conn,
        root_swarm_id=sid,
        owner_session="sess_primary",
        vision_anchor={"goal": "Deliver verified feature"},
        loop_spec={"project_root": str(proj)},
    )
    bus.roster_upsert(conn, sid, "sess_coord", role_name="coordinator", role_profile="coordinator", parent_session="sess_primary", state="waiting")
    bus.roster_upsert(conn, sid, "sess_c1", role_name="engine", role_profile="coder", parent_session="sess_coord", state="waiting")
    bus.roster_upsert(conn, sid, "sess_c2", role_name="renderer", role_profile="coder", parent_session="sess_coord", state="waiting")
    bus.roster_upsert(conn, sid, "sess_vf", role_name="verifier-final", role_profile="verifier", parent_session="sess_coord", state="waiting")
    bus.roster_upsert(conn, sid, "sess_vr", role_name="verifier-renderer", role_profile="verifier", parent_session="sess_coord", state="waiting")
    bus.roster_upsert(conn, sid, "sess_critic", role_name="critic", role_profile="critic", parent_session="sess_coord", state="waiting")

    st1 = bus.step_create(conn, sid, "engine", role_profile="coder", lane_key="engine")
    bus.step_claim_cas(conn, sid, "sess_c1", role_name="engine", lane_key="engine", step_id=st1)
    bus.evidence_record(conn, sid, st1, 1, "sess_c1", "pytest -q", 0, "")
    bus.step_submit(conn, sid, st1, "sess_c1", status="done", summary="engine built", files_changed=["engine.py"])

    st2 = bus.step_create(conn, sid, "renderer", role_profile="coder", lane_key="renderer")
    bus.step_claim_cas(conn, sid, "sess_c2", role_name="renderer", lane_key="renderer", step_id=st2)
    bus.evidence_record(conn, sid, st2, 1, "sess_c2", "pytest -q", 0, "")
    bus.step_submit(conn, sid, st2, "sess_c2", status="done", summary="renderer built", files_changed=["renderer.py"])

    # Independent fresh PASS verdicts from @verifier-final and @verifier-renderer.
    st_vf = bus.step_create(conn, sid, "verifier-final", role_profile="verifier", lane_key="verifier-final")
    bus.step_claim_cas(conn, sid, "sess_vf", role_name="verifier-final", lane_key="verifier-final", step_id=st_vf)
    bus.verdict_record(conn, sid, st1, 1, "sess_vf", "PASS", "engine independently verified")
    bus.step_mark_done(conn, sid, st_vf, "done")

    st_vr = bus.step_create(conn, sid, "verifier-renderer", role_profile="verifier", lane_key="verifier-renderer")
    bus.step_claim_cas(conn, sid, "sess_vr", role_name="verifier-renderer", lane_key="verifier-renderer", step_id=st_vr)
    bus.verdict_record(conn, sid, st2, 1, "sess_vr", "PASS", "renderer independently verified")
    bus.step_mark_done(conn, sid, st_vr, "done")
    conn.commit()
    return st1, st2


def test_replay_sw7fd7_coordinator_step_control_enables_clean_verified_close(env):
    """@coordinator skips superseded frozen @critic steps via step_control -> normal close succeeds verified=True without force!"""
    conn, proj = env["conn"], env["proj"]
    sid = "sw-replay-clean"
    _setup_verified_deliverables(conn, sid, proj)

    st_cr1 = bus.step_create(conn, sid, "critic-pass1", role_profile="critic", lane_key="critic")
    st_cr2 = bus.step_create(conn, sid, "critic-pass2", role_profile="critic", lane_key="critic")
    _freeze_step(conn, sid, st_cr1, "sess_critic", reason="pass-1 critic frozen")
    _freeze_step(conn, sid, st_cr2, "sess_critic", reason="pass-2 critic frozen")

    # @coordinator cleanly skips both superseded frozen critic steps via step_control.
    for st_cr in (st_cr1, st_cr2):
        r = json.loads(
            tools.hive_scope({"action": "step_control", "scope_id": sid, "step_id": st_cr, "op": "skip", "reason": "superseded by fresh verifiers"}, session_id="sess_coord")
        )
        assert r["ok"] is True and r["status"] == "skipped", r

    # Normal close (force=False!) succeeds and marks verified=True everywhere.
    closed = json.loads(tools.hive_scope({"action": "close", "scope_id": sid, "summary": "All verified"}, session_id="sess_coord"))
    assert closed["ok"] is True and closed["closed"] is True and closed["verified"] is True, closed
    assert closed.get("forced") is not True, closed

    sc_row = bus.scope_get(conn, sid)
    assert sc_row["state"] == "closed"
    assert sc_row["closed_by"] != "forced"
    cap = bus.scope_close_capsule(conn, sid)
    assert cap.get("verified") is True, cap
    bs = board_state.state_payload(conn, sid, viewer="sess_primary", scope_id=sid)
    assert bs["overview"]["mission_phase"]["verified"] is True


def test_force_close_with_verified_deliverables_and_frozen_critic_stays_verified_true(env):
    """Even when force=True is passed, if all active deliverables are done + independently PASS-verified
    (only superseded frozen/skipped judge steps remained), verified MUST be True in return, capsule, receipt, and board."""
    conn, proj = env["conn"], env["proj"]
    sid = "sw-replay-force-verified"
    _setup_verified_deliverables(conn, sid, proj)

    st_cr = bus.step_create(conn, sid, "critic-frozen", role_profile="critic", lane_key="critic")
    _freeze_step(conn, sid, st_cr, "sess_critic", reason="superseded pass-1")

    closed = json.loads(
        tools.hive_scope({"action": "close", "scope_id": sid, "force": True, "summary": "Verified deliverables shipped"}, session_id="sess_coord")
    )
    assert closed["ok"] is True and closed["closed"] is True and closed["verified"] is True, closed

    sc_row = bus.scope_get(conn, sid)
    assert sc_row["state"] == "closed"
    assert sc_row["closed_by"] != "forced", sc_row
    cap = bus.scope_close_capsule(conn, sid)
    assert cap.get("verified") is True, cap
    bs = board_state.state_payload(conn, sid, viewer="sess_primary", scope_id=sid)
    assert bs["overview"]["mission_phase"]["verified"] is True


def test_force_close_stays_strictly_fail_closed_for_unfinished_or_failed_deliverables(env):
    conn, proj = env["conn"], env["proj"]

    # Case A: one writer PASS, second writer FAILED -> verified MUST be False, closed_by='forced'.
    sid_a = "sw-failclosed-failed-writer"
    st1_a, st2_a = _setup_verified_deliverables(conn, sid_a, proj)
    conn.execute("UPDATE steps SET status='failed' WHERE scope_id=? AND step_id=?", (sid_a, st2_a))
    conn.commit()
    res_a = json.loads(tools.hive_scope({"action": "close", "scope_id": sid_a, "force": True, "summary": "partial"}, session_id="sess_primary"))
    assert res_a["ok"] is True and res_a["verified"] is False, res_a
    assert bus.scope_close_capsule(conn, sid_a).get("verified") is False
    assert bus.scope_get(conn, sid_a)["closed_by"] == "forced"

    # Case B: one writer PASS, second writer latest verdict is FAIL -> verified MUST be False.
    sid_b = "sw-failclosed-fail-verdict"
    _st1_b, st2_b = _setup_verified_deliverables(conn, sid_b, proj)
    bus.verdict_record(conn, sid_b, st2_b, 1, "sess_vr", "FAIL", "regression found")
    conn.commit()
    res_b = json.loads(tools.hive_scope({"action": "close", "scope_id": sid_b, "force": True, "summary": "has FAIL"}, session_id="sess_primary"))
    assert res_b["ok"] is True and res_b["verified"] is False, res_b
    assert bus.scope_close_capsule(conn, sid_b).get("verified") is False
    assert bus.scope_get(conn, sid_b)["closed_by"] == "forced"

    # Case C: non-software research deliverable left active/unfinished on force=True -> verified MUST be False.
    sid_c = "sw-failclosed-research"
    bus.scope_open(conn, root_swarm_id=sid_c, owner_session="sess_primary", vision_anchor={"goal": "Market research"}, domain_profile="research")
    bus.roster_upsert(conn, sid_c, "sess_res", role_name="market-researcher", role_profile="researcher", parent_session="sess_primary", state="active")
    st_r = bus.step_create(conn, sid_c, "market-researcher", role_profile="researcher", lane_key="market-researcher")
    bus.step_claim_cas(conn, sid_c, "sess_res", role_name="market-researcher", lane_key="market-researcher", step_id=st_r)
    conn.commit()
    res_c = json.loads(tools.hive_scope({"action": "close", "scope_id": sid_c, "force": True, "summary": "aborted research"}, session_id="sess_primary"))
    assert res_c["ok"] is True and res_c["verified"] is False, res_c
    assert bus.scope_close_capsule(conn, sid_c).get("verified") is False
    assert bus.scope_get(conn, sid_c)["closed_by"] == "forced"


# ── 4. Domain-neutral launch step role normalization (P0-3) ──────────────────


def test_normalize_launch_step_role_domain_neutral_and_software_preserved():
    # Knowledge-work, audit, writing, and analysis slugs must NOT silently escalate to full-write coder.
    assert t_scope._normalize_launch_step_role("market-researcher") == ("researcher", "market-researcher")
    assert t_scope._normalize_launch_step_role("fact-checker") == ("auditor", "fact-checker")
    assert t_scope._normalize_launch_step_role("security-auditor") == ("auditor", "security-auditor")
    assert t_scope._normalize_launch_step_role("ux-critic") == ("critic", "ux-critic")
    assert t_scope._normalize_launch_step_role("tech-writer") == ("documenter", "tech-writer")
    assert t_scope._normalize_launch_step_role("data-analyst") == ("analyst", "data-analyst")
    assert t_scope._normalize_launch_step_role("copy-editor") == ("editor", "copy-editor")

    # Software builder slugs continue to normalize to writable coder with persona preserved.
    for slug in ("engine-dev", "audio-dev", "ui-dev", "backend-api", "integrator"):
        role, persona = t_scope._normalize_launch_step_role(slug)
        assert role == "coder" and persona == slug, (slug, role, persona)
