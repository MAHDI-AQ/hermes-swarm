"""Iteration 7B-C (Sovereign Primary Control Plane & Slop Removal) tests.

Hermetic tests using ``tmp_path`` and synthetic fixtures only (EL-15 / EL-20 safe).
"""
from __future__ import annotations

import json
from pathlib import Path
from unittest import mock

import pytest

from _kit import load

bus = load("bus")
tools = load("tools")
common = load("_tools.common")
schemas = load("schemas")
layout = load("_brain.layout")
ledger = load("_brain.ledger")
p_cfg = load("_policies.config")
p_prof = load("_policies.profiles")
f_cat = load("_policies.feature_catalog")
skill_router = load("_spaces.skill_router")
init = load("__init__")


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    home = tmp_path / "hermes_home"
    home.mkdir(parents=True, exist_ok=True)
    proj = tmp_path / "project"
    proj.mkdir(parents=True, exist_ok=True)
    db = home / "plugin-data" / "swarm-bus" / "swarm_bus.db"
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


def _open_squad(env, sid: str = "sw-ctrl"):
    conn = env["conn"]
    bus.scope_open(
        conn,
        root_swarm_id=sid,
        owner_session="owner_p",
        vision_anchor="control plane test",
        loop_spec={"project_root": str(env["proj"])},
    )
    bus.roster_upsert(conn, sid, "w_coder", role_name="coder", role_profile="coder", parent_session="owner_p")
    bus.roster_upsert(conn, sid, "w_judge", role_name="verifier", role_profile="verifier", parent_session="owner_p")
    st = bus.step_create(conn, sid, "coder", role_profile="coder", lane_key="coder")
    conn.commit()
    return sid, st


# ── Sovereign Primary Control Plane: budget / set_limits / unfreeze ──────────


def test_sovereign_budget_set_limits_and_unfreeze_and_rbac(env):
    sid, _st = _open_squad(env)

    # Default scope is unlimited with pct_used=None.
    st_res = json.loads(tools.hive_scope({"action": "status", "scope_id": sid}, session_id="owner_p"))
    assert st_res["ok"] is True
    assert st_res["budget_summary"]["unlimited"] is True
    assert st_res["budget_summary"]["pct_used"] is None
    assert st_res["proactive_suggestions"] == "off"

    # Worker/judge cannot mutate limits or inspect/step_control/member_control (EL-02).
    for act in ("set_limits", "unfreeze", "inspect", "step_control", "member_control", "config"):
        denied = json.loads(tools.hive_scope({"action": act, "scope_id": sid}, session_id="w_coder"))
        assert denied["ok"] is False and denied["error_code"] == "unauthorized", (act, denied)

    # Worker/judge cannot bypass config RBAC by passing empty or nonexistent scope_id (EL-02).
    for cfg_act in ("config", "plugin_config"):
        for fake_sid in ("", "no_such_scope_xyz"):
            denied_empty = json.loads(
                tools.hive_scope(
                    {"action": cfg_act, "scope_id": fake_sid, "op": "set", "key": "proactive_suggestions", "value": "frequent"},
                    session_id="w_coder",
                )
            )
            assert denied_empty["ok"] is False and denied_empty["error_code"] == "unauthorized", (cfg_act, fake_sid, denied_empty)

    # Foreign non-member session cannot call config against another owner's scope_id.
    denied_foreign = json.loads(
        tools.hive_scope(
            {"action": "config", "scope_id": sid, "op": "set", "key": "proactive_suggestions", "value": "frequent"},
            session_id="foreign_attacker",
        )
    )
    assert denied_foreign["ok"] is False and denied_foreign["error_code"] == "unauthorized", denied_foreign

    # Set explicit limit -> non-null pct_used and binding_limit.
    s1 = json.loads(
        tools.hive_scope(
            {"action": "set_limits", "scope_id": sid, "max_tokens": 1000, "freeze_action": "pause_workers"},
            session_id="owner_p",
        )
    )
    assert s1["ok"] is True, s1
    assert s1["budget_summary"]["unlimited"] is False
    assert s1["budget_summary"]["limits"]["max_tokens"] == 1000
    assert s1["budget_summary"]["freeze_action"] == "pause_workers"

    # Unfreeze with 2x multiplier doubles max_tokens and clears freeze flags.
    conn = env["conn"]
    raw_bj = json.loads(conn.execute("SELECT budget_json FROM scopes WHERE scope_id=?", (sid,)).fetchone()[0])
    raw_bj["status"] = "freeze_100"
    raw_bj["reserve_locked"] = True
    raw_bj["freeze_reason"] = "hit max_tokens"
    conn.execute("UPDATE scopes SET budget_json=? WHERE scope_id=?", (json.dumps(raw_bj), sid))
    conn.commit()

    u2 = json.loads(
        tools.hive_scope({"action": "unfreeze", "scope_id": sid, "raise_multiplier": 2.0, "resume": True}, session_id="owner_p")
    )
    assert u2["ok"] is True and u2["unfrozen"] is True
    assert u2["budget_summary"]["limits"]["max_tokens"] == 2000
    assert u2["budget_summary"]["status"] == "ok"
    assert u2["budget_summary"]["reserve_locked"] is False
    assert u2["budget_summary"]["freeze_reason"] == ""

    # clear_all=True restores unlimited=True, pct_used=None.
    u_inf = json.loads(
        tools.hive_scope({"action": "set_limits", "scope_id": sid, "clear_all": True}, session_id="owner_p")
    )
    assert u_inf["ok"] is True
    assert u_inf["budget_summary"]["unlimited"] is True
    assert u_inf["budget_summary"]["pct_used"] is None

    # EL-03: cancelled/terminal scope must reject unfreeze and set_limits(resume=True) without clearing user_stopped.
    conn.execute(
        "UPDATE scopes SET state='cancelled', closed_ts=123456.0, loop_spec_json=? WHERE scope_id=?",
        (json.dumps({"user_stopped": True, "suspended": True}), sid),
    )
    conn.commit()
    for term_args in (
        {"action": "unfreeze", "scope_id": sid, "resume": True},
        {"action": "set_limits", "scope_id": sid, "max_tokens": 5000, "resume": True},
    ):
        term_res = json.loads(tools.hive_scope(term_args, session_id="owner_p"))
        assert term_res["ok"] is False and term_res["error_code"] == "scope_terminal", (term_args, term_res)
    lp_after = json.loads(conn.execute("SELECT loop_spec_json FROM scopes WHERE scope_id=?", (sid,)).fetchone()[0])
    assert lp_after.get("user_stopped") is True


# ── Sovereign inspect / step_control / member_control ────────────────────────


def test_sovereign_inspect_step_and_member_control(env):
    sid, st = _open_squad(env)
    insp = json.loads(tools.hive_scope({"action": "inspect", "scope_id": sid}, session_id="owner_p"))
    assert insp["ok"] is True, insp
    assert "budget_summary" in insp
    assert any(s["step_id"] == st for s in insp["steps"])
    assert any(m["name"] == "coder" for m in insp["members"])

    sc_pause = json.loads(tools.hive_scope({"action": "step_control", "scope_id": sid, "step_id": st, "op": "pause"}, session_id="owner_p"))
    assert sc_pause["ok"] is True and sc_pause["status"] == "paused"

    sc_res = json.loads(tools.hive_scope({"action": "step_control", "scope_id": sid, "step_id": st, "op": "resume"}, session_id="owner_p"))
    assert sc_res["ok"] is True and sc_res["status"] == "pending"

    sc_skip = json.loads(tools.hive_scope({"action": "step_control", "scope_id": sid, "step_id": st, "op": "skip"}, session_id="owner_p"))
    assert sc_skip["ok"] is True and sc_skip["status"] == "skipped"

    mc_pause = json.loads(tools.hive_scope({"action": "member_control", "scope_id": sid, "member": "coder", "op": "pause"}, session_id="owner_p"))
    assert mc_pause["ok"] is True and mc_pause["op"] == "pause"

    mc_res = json.loads(tools.hive_scope({"action": "member_control", "scope_id": sid, "member": "coder", "op": "resume"}, session_id="owner_p"))
    assert mc_res["ok"] is True and mc_res["op"] == "resume"

    mc_ret = json.loads(tools.hive_scope({"action": "member_control", "scope_id": sid, "member": "coder", "op": "retire"}, session_id="owner_p"))
    assert mc_ret["ok"] is True and mc_ret["op"] == "retire"


# ── capabilities overhaul & Concierge default off ────────────────────────────


def test_capabilities_indexes_control_plane_and_compact_miss():
    assert p_cfg.CONFIG_DEFAULTS["proactive_suggestions"] == "off"
    assert p_cfg.normalize_proactive_suggestions(None) == "off"
    assert p_cfg.resolve_proactive_suggestions() == "off"
    assert f_cat._normalize_pitch_mode("") == "off"

    # Natural multi-word query finds partial matches instead of returning 0!
    res_q = json.loads(tools.hive_scope({"action": "capabilities", "query": "raise budget limit"}, session_id="owner_p"))
    assert res_q["ok"] is True
    assert res_q["count"] >= 1
    ids = {f["id"] for f in res_q["features"]}
    assert any("budget" in i or "limit" in i or "unfreeze" in i for i in ids), ids

    # Total miss returns compact payload (<= 450 chars, no 3KB contract dump).
    raw_miss = tools.hive_scope({"action": "capabilities", "query": "zzqxyznonexistent"}, session_id="owner_p")
    assert len(raw_miss) <= 450, raw_miss
    miss = json.loads(raw_miss)
    assert miss["ok"] is True and miss["count"] == 0
    assert "budget" in miss["hint"]


# ── [A-07] split response vs scope token env var names ───────────────────────


def test_a07_response_max_tokens_env_split():
    assert p_prof.RUNAWAY_LIMIT_DEFAULTS["child_response_max_tokens"] == 8192
    assert p_prof.RUNAWAY_LIMIT_ENV["child_response_max_tokens"] == "HERMES_SWARM_MAX_RESPONSE_TOKENS"
    assert p_prof.RUNAWAY_LIMIT_ENV["max_tokens_default"] == "HERMES_SWARM_MAX_RESPONSE_TOKENS"


# ── [EL-13] brain locks routed strictly under external_state_root()/tmp ──────


def test_el13_brain_lock_file_under_external_state_root(env):
    lp = layout._lock_file_for(env["proj"] / "NORTH_STAR.md")
    state_root = layout.external_state_root()
    assert str(lp).startswith(str(state_root)), (lp, state_root)
    assert "brain-locks" in lp.parts


# ── [SCH-01..06] schema hygiene & honest budget_exceeded hint ────────────────


def test_schema_hygiene_and_budget_hint():
    actions = set(schemas.HIVE_SCOPE["parameters"]["properties"]["action"]["enum"])
    for req in ("budget", "limits", "set_limits", "unfreeze", "config", "plugin_config", "inspect", "step_control", "member_control"):
        assert req in actions, f"missing {req}"
    rev_props = schemas.HIVE_REVIEW["parameters"]["properties"]
    assert "contract_schema" not in rev_props
    assert "required_fields" not in rev_props
    hint = common._NEXT_HINTS["budget_exceeded"]
    assert "unfreeze" in hint and "set_limits" in hint
    assert "Primary tools remain unlocked" in hint


# ── [skill_router] honor user config > 8 and 0 = unlimited ───────────────────


def test_skill_router_honors_explicit_high_limit_and_zero_unlimited():
    assert skill_router.resolve_max_auto_skills(12) == 12
    assert skill_router.resolve_max_auto_skills(0) == 0


# ── [ORA-08] run_step_evidence crash surfaces error instead of silent swallow ─


def test_ora08_run_step_evidence_crash_is_surfaced(env):
    sid, st = _open_squad(env)
    conn = env["conn"]
    bus.step_claim_cas(conn, sid, "w_coder", role_name="coder", lane_key="coder", step_id=st)
    conn.execute("UPDATE steps SET evidence_cmd='pytest -q' WHERE scope_id=? AND step_id=?", (sid, st))
    conn.commit()
    with mock.patch.object(bus, "run_step_evidence", side_effect=RuntimeError("oracle boom")):
        res = json.loads(
            tools.hive_submit(
                {"scope_id": sid, "step_id": st, "outcome": "done", "summary": "finished work"},
                session_id="w_coder",
            )
        )
    assert res["ok"] is False
    assert "oracle boom" in json.dumps(res)


# ── [FX-DUP] hive_submit(done) clears roster.pending_wake ────────────────────


def test_fx_dup_submit_done_clears_pending_wake(env):
    sid, st = _open_squad(env)
    conn = env["conn"]
    bus.step_claim_cas(conn, sid, "w_coder", role_name="coder", lane_key="coder", step_id=st)
    bus.evidence_record(conn, sid, st, 1, "w_coder", "pytest -q", 0, git_tree_sha="")
    conn.execute("UPDATE roster SET pending_wake = 1 WHERE scope_id = ? AND child_session = 'w_coder'", (sid,))
    conn.commit()
    res = json.loads(
        tools.hive_submit(
            {"scope_id": sid, "step_id": st, "outcome": "done", "summary": "implemented feature"},
            session_id="w_coder",
        )
    )
    assert res["ok"] is True, res
    pw = conn.execute("SELECT pending_wake FROM roster WHERE scope_id=? AND child_session='w_coder'", (sid,)).fetchone()[0]
    assert int(pw or 0) == 0


# ── [collab] hive_artifact(fetch, max_chars=...) honors caller cap ───────────


def test_collab_artifact_fetch_honors_max_chars(env):
    sid, _st = _open_squad(env)
    conn = env["conn"]
    body = "A" * 20_000
    art = bus.artifact_add(conn, sid, "w_coder", "big.txt", type_value="report", body=body, mime_type="text/plain")
    conn.commit()
    res_big = json.loads(
        tools.hive_artifact({"action": "fetch", "scope_id": sid, "artifact_id": art["id"], "max_chars": 25000}, session_id="owner_p")
    )
    assert res_big["ok"] is True
    assert res_big["truncated"] is False
    assert len(res_big["content"]) > 19_000
