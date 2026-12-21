"""v0.35.0 Lane L1 regression tests: file-level disjoint roots, pocket sizing, EL-02 judge gate,
wake_exempt spawn announcements, auto-verifier adoption, and requeue cleanup.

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
spawn_mod = load("_tools.spawn")
tgate = load("_runner.topology_gate")

PRIMARY = "sess_l1_primary"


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
    monkeypatch.setattr(
        tools._driver,
        "_spawn_step",
        lambda *a, **kw: {"ok": True, "launched": True, "child_session": f"child_{kw.get('step_id', 1)}"},
    )
    conn = bus.connect(str(db))
    yield {"home": home, "proj": proj, "db": db, "conn": conn}
    conn.close()
    bus.close_pooled(str(db))


# ── 1. File-level disjoint_write_roots ───────────────────────────────────────


def test_l1_disjoint_write_roots_preserves_sibling_filenames(tmp_path: Path):
    gf = tmp_path / "greenfield"
    gf.mkdir()
    steps = [
        {"name": "physics", "role": "coder", "paths": ["app/js/physics.js"], "objective": "physics"},
        {"name": "audio", "role": "coder", "paths": ["app/js/audio.js"], "objective": "audio"},
        {"name": "logic", "role": "coder", "paths": ["app/js/game.js"], "objective": "logic"},
        {"name": "render", "role": "coder", "paths": ["app/js/render.js"], "objective": "render"},
        {"name": "qa", "role": "verifier", "paths": [], "objective": "verify"},
    ]
    roots = tgate.disjoint_write_roots(steps)
    assert roots == (
        "app/js/physics.js",
        "app/js/audio.js",
        "app/js/game.js",
        "app/js/render.js",
    ), roots

    adm = tgate.admit_topology(project_root=gf, steps=steps)
    assert adm.tier == "tier_2"
    assert adm.needs_coordinator is False
    assert adm.max_workers == 4
    assert len(adm.disjoint_roots) == 4

    # Overlap on the exact same file still collapses to empty ().
    overlap = [
        {"name": "a", "role": "coder", "paths": ["app/js/shared.js"], "objective": "a"},
        {"name": "b", "role": "coder", "paths": ["app/js/shared.js"], "objective": "b"},
    ]
    assert tgate.disjoint_write_roots(overlap) == ()


# ── 2. Honest primary_direct pocket sizing (5-step DAG -> P5, not P3) ────────


def test_l1_primary_direct_launch_sizes_pocket_from_disjoint_builders(env):
    steps = [
        {"name": "physics", "role": "coder", "paths": ["app/js/physics.js"], "objective": "build physics"},
        {"name": "audio", "role": "coder", "paths": ["app/js/audio.js"], "objective": "build audio"},
        {"name": "logic", "role": "coder", "paths": ["app/js/game.js"], "objective": "build logic"},
        {"name": "render", "role": "coder", "paths": ["app/js/render.js"], "objective": "build render"},
        {"name": "qa", "role": "verifier", "depends_on_indices": [0, 1, 2, 3], "objective": "Verify the built app"},
    ]
    raw = tools.hive_scope(
        {
            "action": "launch",
            "goal": "build modular web app",
            "needs_coordinator": False,
            "auto_team": False,
            "steps": steps,
            "wait": False,
            "project_root": str(env["proj"]),
        },
        session_id=PRIMARY,
    )
    out = json.loads(raw)
    assert out["ok"] is True, out
    sid = out["scope_id"]
    assert out["profile"]["profile"] != "P3", out["profile"]
    assert out["profile"]["source"] == "primary_direct"
    sc = bus.scope_get(env["conn"], sid)
    lp = json.loads(sc["loop_spec_json"])
    assert lp["pocket_max_specialists"] == 4
    allowance = spawn_mod._pocket_specialist_allowance(env["conn"], sid, dict(sc))
    assert allowance is not None
    assert allowance["allowed"] is True
    assert allowance["allowance"] >= 4

    # Explicit profile='P5' without primary_direct keeps the Vision-Only guard.
    exp_out = json.loads(
        tools.hive_scope(
            {"action": "launch", "goal": "explicit squad", "profile": "P5", "auto_team": False, "wait": False},
            session_id=PRIMARY,
        )
    )
    assert exp_out["ok"] is True
    exp_sc = dict(bus.scope_get(env["conn"], exp_out["scope_id"]))
    assert spawn_mod._pocket_specialist_allowance(env["conn"], exp_out["scope_id"], exp_sc) is None


# ── 3. pocket_full excludes dormant, done, and retired seats ─────────────────


def test_l1_pocket_allowance_excludes_dormant_done_and_retired(env):
    sid = "sw-l1-pocket"
    bus.scope_open(
        env["conn"],
        root_swarm_id=sid,
        owner_session=PRIMARY,
        vision_anchor="pocket test",
        scope_id=sid,
        loop_spec={"profile": "P3", "profile_source": "primary_direct", "launch_mode": "primary_direct", "needs_coordinator": False},
    )
    bus.roster_upsert(env["conn"], sid, "s_active", role_name="b1", role_profile="coder", parent_session=PRIMARY, state="active")
    bus.roster_upsert(env["conn"], sid, "s_idle", role_name="b2", role_profile="coder", parent_session=PRIMARY, state="idle")
    bus.roster_upsert(env["conn"], sid, "s_dormant", role_name="b3", role_profile="coder", parent_session=PRIMARY, state="dormant")
    bus.roster_upsert(env["conn"], sid, "s_done", role_name="b4", role_profile="coder", parent_session=PRIMARY, state="waiting")
    env["conn"].execute("UPDATE roster SET state='done' WHERE scope_id=? AND child_session='s_done'", (sid,))
    env["conn"].commit()
    bus.roster_upsert(env["conn"], sid, "s_retired", role_name="b5", role_profile="coder", parent_session=PRIMARY, state="retired")
    env["conn"].commit()

    sc = dict(bus.scope_get(env["conn"], sid))
    allowance = spawn_mod._pocket_specialist_allowance(env["conn"], sid, sc)
    assert allowance is not None
    assert allowance["live_specialists"] == 2
    assert allowance["allowance"] == 2
    assert allowance["allowed"] is False

    # Retiring/dormant-ing one active seat frees a slot immediately.
    env["conn"].execute("UPDATE roster SET state='dormant' WHERE scope_id=? AND child_session='s_active'", (sid,))
    env["conn"].commit()
    allowance2 = spawn_mod._pocket_specialist_allowance(env["conn"], sid, sc)
    assert allowance2["live_specialists"] == 1
    assert allowance2["allowed"] is True


# ── 4. EL-02 hard-fail judge paths= and write-verb briefs ────────────────────


def test_l1_judge_rejects_write_paths_and_creation_objectives(env):
    sid = "sw-l1-judge"
    bus.scope_open(env["conn"], root_swarm_id=sid, owner_session=PRIMARY, vision_anchor="judge test", scope_id=sid)
    bus.roster_upsert(env["conn"], sid, "coord_l1", role_name="coordinator", role_profile="coordinator", parent_session=PRIMARY)
    env["conn"].commit()

    # 1. paths= on verifier -> hard fail, zero step created.
    r_paths = json.loads(
        tools.hive_spawn(
            {
                "scope_id": sid,
                "name": "qa-bad-paths",
                "role": "verifier",
                "brief": "Verify the physics engine",
                "paths": ["app/js/physics.js"],
            },
            session_id="coord_l1",
        )
    )
    assert r_paths["ok"] is False
    assert r_paths["error_code"] == "judge_write_paths_forbidden", r_paths
    assert env["conn"].execute("SELECT COUNT(*) FROM steps WHERE scope_id=? AND lane_key='qa-bad-paths'", (sid,)).fetchone()[0] == 0

    # 2. Deliverable-creation verb brief on verifier -> hard fail, zero step created.
    r_verb = json.loads(
        tools.hive_spawn(
            {
                "scope_id": sid,
                "name": "qa-bad-brief",
                "role": "verifier",
                "brief": "Create the missing tooling and docs: scripts/serve.mjs, package.json, README.md",
            },
            session_id="coord_l1",
        )
    )
    assert r_verb["ok"] is False
    assert r_verb["error_code"] == "judge_write_objective_forbidden", r_verb
    assert env["conn"].execute("SELECT COUNT(*) FROM steps WHERE scope_id=? AND lane_key='qa-bad-brief'", (sid,)).fetchone()[0] == 0

    # 3. Scratch-only report brief with review_paths -> allowed!
    r_ok = json.loads(
        tools.hive_spawn(
            {
                "scope_id": sid,
                "name": "qa-ok",
                "role": "verifier",
                "brief": "Write a verification findings report in SCRATCH_DIR after inspecting the app",
                "review_paths": ["app/js/physics.js"],
            },
            session_id="coord_l1",
        )
    )
    assert r_ok["ok"] is True, r_ok


# ── 5. Spawn announcement sets wake_exempt=1 & advances wake floor ───────────


def test_l1_spawn_announcement_is_wake_exempt_and_advances_cursor(env):
    sid = "sw-l1-echo"
    bus.scope_open(env["conn"], root_swarm_id=sid, owner_session=PRIMARY, vision_anchor="echo test", scope_id=sid)
    bus.roster_upsert(env["conn"], sid, "qa2_sid", role_name="qa2", role_profile="verifier", parent_session=PRIMARY)
    env["conn"].commit()

    spawn_mod._record_spawn_dispatch_msg(
        env["conn"],
        sid,
        sender_session=PRIMARY,
        lane_name="qa2",
        role_profile="verifier",
        objective="Independent read-only verification",
        child_session="qa2_sid",
    )
    row = env["conn"].execute(
        "SELECT id, kind, wake_exempt, to_session FROM messages WHERE scope_id=? ORDER BY id DESC LIMIT 1",
        (sid,),
    ).fetchone()
    assert row is not None
    assert row["kind"] == "info"
    assert int(row["wake_exempt"]) == 1
    assert row["to_session"] == "qa2_sid"
    assert bus.unread_mentions_for(env["conn"], sid, "qa2_sid", include_broadcast=False) == []


# ── 6. Manual -> Auto Verifier Adoption + Requeue Stale Field Cleanup ────────


def test_l1_adopts_active_auto_verifier_instead_of_duplicating(env):
    sid = "sw-l1-adopt"
    bus.scope_open(env["conn"], root_swarm_id=sid, owner_session=PRIMARY, vision_anchor="adopt test", scope_id=sid)
    bus.roster_upsert(env["conn"], sid, "coord_a", role_name="coordinator", role_profile="coordinator", parent_session=PRIMARY)
    b_step = bus.step_create(env["conn"], sid, name="builder", role_profile="coder", work_packet={"objective": "build"})
    av_step = bus.step_create(
        env["conn"],
        sid,
        name="verify-round",
        role_profile="verifier",
        depends_on=[b_step],
        work_packet={"objective": "auto verify", "baton_engine": True, "round_verifier": True, "review_paths": ["app/js/"]},
    )
    env["conn"].execute("UPDATE steps SET status='active', child_session='av_sid' WHERE scope_id=? AND step_id=?", (sid, av_step))
    env["conn"].commit()

    res = json.loads(
        tools.hive_spawn(
            {
                "scope_id": sid,
                "name": "qa2",
                "role": "verifier",
                "brief": "Verify app changes read-only",
                "depends_on": [b_step],
                "review_paths": ["app/js/"],
            },
            session_id="coord_a",
        )
    )
    assert res["ok"] is True, res
    assert res.get("reused_active_verifier") is True
    assert res.get("deduped") is True
    assert res["step_id"] == av_step
    total_judges = env["conn"].execute(
        "SELECT COUNT(*) FROM steps WHERE scope_id=? AND role_profile='verifier'", (sid,)
    ).fetchone()[0]
    assert total_judges == 1


def test_l1_requeue_relaunch_clears_stale_packet_fields_and_refreshes_deps(env):
    sid = "sw-l1-requeue"
    bus.scope_open(env["conn"], root_swarm_id=sid, owner_session=PRIMARY, vision_anchor="requeue test", scope_id=sid)
    bus.roster_upsert(env["conn"], sid, "coord_r", role_name="coordinator", role_profile="coordinator", parent_session=PRIMARY)
    b1 = bus.step_create(env["conn"], sid, name="b1", role_profile="coder", work_packet={"objective": "build 1"})
    b2 = bus.step_create(env["conn"], sid, name="tooling", role_profile="coder", work_packet={"objective": "build 2"})
    env["conn"].execute("UPDATE steps SET status='done' WHERE scope_id=? AND step_id IN (?, ?)", (sid, b1, b2))
    env["conn"].commit()
    v_step = bus.step_create(
        env["conn"],
        sid,
        name="qa",
        role_profile="verifier",
        depends_on=[],
        work_packet={
            "objective": "old objective",
            "review_paths": ["old/path.py"],
            "precomputed_verify_bundle": {"stale": True},
            "judge_paths_warning": "old warning",
        },
    )
    env["conn"].execute("UPDATE steps SET status='pending', child_session='' WHERE scope_id=? AND step_id=?", (sid, v_step))
    env["conn"].commit()

    res = json.loads(
        tools.hive_spawn(
            {
                "scope_id": sid,
                "step_id": v_step,
                "name": "qa2",
                "role": "verifier",
                "brief": "Verify completed app and tooling read-only",
            },
            session_id="coord_r",
        )
    )
    assert res["ok"] is True, res
    row = env["conn"].execute("SELECT depends_on_json, work_packet_json FROM steps WHERE scope_id=? AND step_id=?", (sid, v_step)).fetchone()
    pkt = json.loads(row["work_packet_json"])
    assert pkt.get("review_paths") is None
    assert pkt.get("precomputed_verify_bundle") is None
    assert pkt.get("judge_paths_warning") is None
    deps = json.loads(row["depends_on_json"])
    assert set(deps) == {b1, b2}
