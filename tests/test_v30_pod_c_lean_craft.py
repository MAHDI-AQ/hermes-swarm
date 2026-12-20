"""Wave 30.1C — RAM-first brain, <=3-call hive_* protocol diet, proportional craft & exact forensics.

Pins the Pod C acceptance gates:

* ``_brain.layout.brain_storage_mode`` returns ``ram_ephemeral`` for single-wave
  ``needs_coordinator=False`` scopes and auto-promotes to ``disk_durable`` on compaction, retry,
  coordinator/multi-workstream, iterative_refinement/magentic and multi-round campaigns.
* A single-wave scope creates ZERO on-disk COMPASS/CHECKLIST/NOTES brain files and injects the
  focus pulse from RAM until promotion, at which point state flushes to ``.swarm/brain/*`` + leases.
* A full Primary -> Maker -> Judge -> Close scope needs <= 3 ``hive_*`` calls (1 launch +
  1 maker submit + 1 judge submit) with 0 rejections; submit never bounces on recoverable shape,
  missing summary/files, malformed verdict_data, or a green PrecomputedVerifyBundle.
* ``resumption_idle_gap_s`` is computed from the disjoint union of overlapping seat intervals and
  never exceeds the scope wall clock; token role buckets sum exactly to total run tokens.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from _kit import PLUGIN_DIR, load

bus = load("bus")
tools = load("tools")
init = load("__init__")
schemas = load("schemas")
layout = load("_brain.layout")
brain = load("_brain.__init__")
recitation = load("_brain.recitation")
work_packet = load("_runner.work_packet")
submit_mod = load("_tools.submit")
tasks_mod = load("_tools.tasks")


@pytest.fixture()
def env(tmp_path, monkeypatch):
    home = tmp_path / "hermes-home"
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_SWARM_DATA_DIR", str(home / "plugin-data"))
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    layout.reset_ram_brain_for_tests()
    conn = bus.connect(db, pooled=False)
    project = tmp_path / "project"
    project.mkdir(parents=True, exist_ok=True)
    yield SimpleNamespace(home=home, db=db, conn=conn, project=project, tmp=tmp_path)
    layout.reset_ram_brain_for_tests()
    try:
        tools.set_ctx(None)
    except Exception:
        pass
    init._PLUGIN_CTX = None
    try:
        bus.close_pooled(db)
    except Exception:
        pass


def _open_lean_scope(conn, sid: str, project, *, needs_coordinator: bool = False, **loop_extra):
    loop = {
        "needs_coordinator": needs_coordinator,
        "launch_mode": "primary_direct" if not needs_coordinator else "coordinator",
        "project_root": str(project),
        "topology": "solo",
    }
    loop.update(loop_extra)
    return bus.scope_open(
        conn,
        root_swarm_id=sid,
        scope_id=sid,
        owner_session=f"primary-{sid}",
        tier="B",
        vision_anchor={"goal": "Ship a cohesive single-service CLI"},
        loop_spec=loop,
    )


def _seed_lane(conn, sid: str, name: str, role: str, session: str, *, packet=None, evidence_cmd=""):
    bus.roster_upsert(
        conn,
        sid,
        session,
        role_name=name,
        role_profile=role,
        parent_session=f"primary-{sid}",
        state="active",
    )
    step_id = bus.step_create(
        conn,
        sid,
        name=name,
        role_profile=role,
        lane_key=name,
        evidence_cmd=evidence_cmd,
        work_packet=dict(packet or {"objective": f"Deliver {name}", "workstream": "core"}),
    )
    bus.step_claim_cas(conn, sid, session, role_name=name, lane_key=name, step_id=step_id)
    return step_id


# ── 1. brain_storage_mode contract ───────────────────────────────────────────
def test_brain_storage_mode_classifies_ram_and_disk_scopes():
    assert layout.brain_storage_mode({"needs_coordinator": False}) == "ram_ephemeral"
    assert layout.brain_storage_mode({}) == "ram_ephemeral"
    assert layout.brain_storage_mode({"needs_coordinator": True}) == "disk_durable"
    assert layout.brain_storage_mode({"needs_coordinator": False}, [{"attempt": 2}]) == "disk_durable"
    assert layout.brain_storage_mode({"needs_coordinator": False}, [{"status": "failed"}]) == "disk_durable"
    assert layout.brain_storage_mode({"needs_coordinator": False, "topology": "iterative_refinement"}) == "disk_durable"
    assert layout.brain_storage_mode({"needs_coordinator": False, "topology": "magentic"}) == "disk_durable"
    assert layout.brain_storage_mode({"needs_coordinator": False, "campaign_id": "c-1"}) == "disk_durable"
    assert layout.brain_storage_mode({"needs_coordinator": False, "max_epochs": 3}) == "disk_durable"
    assert layout.brain_storage_mode({"needs_coordinator": False, "workstreams": ["api", "ui"]}) == "disk_durable"
    assert layout.brain_storage_mode({"needs_coordinator": False}, force_disk=True) == "disk_durable"
    assert layout.brain_storage_mode({"needs_coordinator": False}, [{"wave": 2}]) == "disk_durable"


# ── 2. zero disk brain files on single-wave until compaction/retry promotion ─
def test_single_wave_creates_zero_disk_brain_files_until_promotion(env):
    conn, project = env.conn, env.project
    sid = "sw-ram-zero"
    _open_lean_scope(conn, sid, project)
    assert layout.resolve_scope_storage_mode(sid, conn=conn) == "ram_ephemeral"

    step_id = _seed_lane(
        conn,
        sid,
        "builder-1",
        "coder",
        "w-ram",
        packet={
            "objective": "Create app.py with a focused CLI",
            "project_root": str(project),
            "allowed_paths": ["app.py"],
            "workstream": "core",
            "brain_ruled_out_dead_ends": ["Do not write shared global state"],
        },
    )
    # RAM mode: lease path is None -> create_lease writes zero files/dirs.
    assert layout.lease_dir(None, sid, step_id, "coder") is None
    lease = brain.create_lease(None, sid, step_id, "coder", objective="Create app.py")
    assert lease["ok"] is True and lease["lease_dir"] is None
    mission = brain.mission_root(None, sid)
    assert not mission.exists(), "single-wave RAM scope must create no mission/lease files"

    packet_text = work_packet.compile_work_packet(conn, sid, step_id)
    assert "Brain (RAM-first)" in packet_text
    assert "no $SWARM_LEASE_DIR/COMPASS.md" in packet_text
    assert "COMPASS:" not in packet_text
    assert "live in $SWARM_LEASE_DIR/COMPASS.md" not in packet_text
    assert "Create app.py with a focused CLI" in packet_text
    assert not mission.exists() or list(mission.rglob("COMPASS.md")) == []
    assert not mission.exists() or list(mission.rglob("CHECKLIST.json")) == []
    assert not mission.exists() or list(mission.rglob("NOTES.md")) == []

    pulse = recitation.build_pulse(
        "worker",
        project_root=str(project),
        lease_dir="",
        scope=bus.scope_get(conn, sid),
        step=bus.step_get(conn, sid, step_id),
        member=bus.member_row(conn, sid, "w-ram"),
    )
    assert "[COMPASS & FOCUS PULSE] Worker" in pulse
    assert "Create app.py with a focused CLI" in pulse
    assert "RAM-first" in pulse
    assert "Read COMPASS.md" not in pulse

    # Promotion on post_compaction flushes RAM state to .swarm/brain + lease files.
    assert layout.resolve_scope_storage_mode(sid, conn=conn) == "ram_ephemeral"
    recitation.bind_scope("w-ram", sid)
    recitation.note_compaction("w-ram")
    assert layout.resolve_scope_storage_mode(sid, conn=conn) == "disk_durable"
    brain_dir = layout.brain_dir(project)
    assert not (project / ".swarm").exists()
    assert (brain_dir / "NORTH_STAR.md").is_file()
    assert (brain_dir / "ledger.json").is_file()
    handover = (brain_dir / "HANDOVER.md").read_text(encoding="utf-8")
    assert "RAM flush" in handover and "Do not write shared global state" in handover
    lease_dir = layout.lease_dir(None, sid, step_id, "coder")
    assert lease_dir is not None and lease_dir.is_dir()
    assert (lease_dir / "COMPASS.md").is_file()
    assert (lease_dir / "CHECKLIST.json").is_file()
    assert (lease_dir / "NOTES.md").is_file()
    compass = (lease_dir / "COMPASS.md").read_text(encoding="utf-8")
    assert "Create app.py with a focused CLI" in compass


def test_retry_promotes_single_wave_scope_to_disk(env):
    conn, project = env.conn, env.project
    sid = "sw-ram-retry"
    _open_lean_scope(conn, sid, project)
    step_id = _seed_lane(
        conn,
        sid,
        "builder-1",
        "coder",
        "w-retry",
        packet={"objective": "Fix bug", "project_root": str(project), "workstream": "core"},
    )
    layout.ram_brain_register_step(sid, step_id, role="coder", lane_key="builder-1", objective="Fix bug", project_root=str(project))
    assert layout.resolve_scope_storage_mode(sid, conn=conn) == "ram_ephemeral"
    conn.execute("UPDATE steps SET attempt = 2 WHERE scope_id = ? AND step_id = ?", (sid, step_id))
    conn.commit()
    assert layout.resolve_scope_storage_mode(sid, conn=conn) == "disk_durable"
    lease_dir = layout.lease_dir(None, sid, step_id, "coder")
    assert lease_dir is not None
    assert (lease_dir / "COMPASS.md").is_file()
    assert (layout.brain_dir(project) / "HANDOVER.md").is_file()
    assert not (project / ".swarm").exists()


# ── 3. <= 3 hive_* calls across Primary -> Maker -> Judge -> Close ───────────
def test_three_call_protocol_and_zero_bounce_submit(env, monkeypatch):
    conn, project = env.conn, env.project
    sid = "sw-3call"
    _open_lean_scope(conn, sid, project)
    monkeypatch.setattr(submit_mod, "_fold_brain_lease", lambda *a, **k: {})
    monkeypatch.setattr(submit_mod, "_wake_coordinator_on_leaf_submit", lambda *a, **k: None)

    # Primary guidance: exactly one launch call, no status/close polling or chatter.
    primary_guidance = load("_runner.packets.primary").guidance({})
    assert "ONE hive_* call" in primary_guidance
    assert "hive_scope(action='launch', goal='<the full task, spec included>', wait=True)" in primary_guidance
    assert "never batch hive_scope(action='status')" in primary_guidance or "Do NOT poll hive_scope(action='status')" in primary_guidance
    assert "continue_wait" in primary_guidance and "hive_scope(action='resume'" in primary_guidance
    assert "Omit steps" in primary_guidance
    # Coordinator sees the lean protocol too.
    coord_guidance = load("_runner.packets.coordinator").guidance({})
    assert "Lean protocol" in coord_guidance and "hive_post(kind='info')" in coord_guidance
    # Worker proportional craft guidance.
    worker_mod = load("_runner.packets.worker")
    worker_guidance = worker_mod.guidance({"push_only": True, "can_write": True})
    assert "Craft:" in worker_guidance
    assert "proportional, high-signal tests" in worker_guidance and "without padding" in worker_guidance
    assert "consolidated passes" in worker_guidance
    assert "hive_post only for a real blocker" in worker_guidance
    # Role tool projection: push-only leaf -> submit (+ blocker post); judge -> submit only.
    worker_names = [s["name"] for s in schemas.micro_schemas_for_seat("worker", push_only=True)]
    assert "hive_submit" in worker_names and "hive_post" in worker_names
    assert not ({"hive_inbox", "hive_task", "hive_memory", "hive_artifact"} & set(worker_names))
    judge_names = list(schemas.judge_projected_schema_names())
    assert judge_names == ["hive_submit"]
    assert [s["name"] for s in schemas.micro_schemas_for_seat("judge", judge_projected=True)] == ["hive_submit"]

    # Scope launch options schema: v31 Cut 2 keeps only ``wait`` LLM-facing (detach/timeout_s are
    # still parsed by the handler, Loose-In).
    scope_props = schemas.HIVE_SCOPE["parameters"]["properties"]
    assert scope_props["wait"]["type"] == "boolean" and scope_props["wait"]["default"] is False
    assert "detach" not in scope_props and "timeout_s" not in scope_props
    scope_src = (PLUGIN_DIR / "_tools" / "scope.py").read_text(encoding="utf-8")
    assert '"detach"' in scope_src and '"timeout_s"' in scope_src

    # ── call 1: modeled Primary launch (scope + step already opened above) ──
    protocol_calls = 0

    maker_step = _seed_lane(
        conn,
        sid,
        "builder-1",
        "coder",
        "w-maker",
        packet={
            "objective": "Write app.py and its focused test suite",
            "project_root": str(project),
            "allowed_paths": ["app.py", "tests/test_app.py"],
            "workstream": "core",
        },
        evidence_cmd="python -m pytest -q",
    )
    work_packet.compile_work_packet(conn, sid, maker_step)  # registers RAM brain state
    bundle = {
        "diff_stat": " app.py | 20 ++\n tests/test_app.py | 30 ++",
        "unified_diff": "diff --git a/app.py b/app.py\n",
        "builder_test_cmd": "python -m pytest -q",
        "builder_test_rc": 0,
        "builder_test_output": "25 passed",
        "obligation_script_path": "",
        "obligation_rc": None,
        "obligation_output": "",
        "tamper_warnings": [],
    }
    real_submit = tools.hive_submit
    call_log: list[str] = []

    def _counting_submit(args, session_id="", **kwargs):
        nonlocal protocol_calls
        protocol_calls += 1
        call_log.append(str(session_id or "?"))
        return real_submit(args, session_id=session_id, **kwargs)

    monkeypatch.setattr(tools, "hive_submit", _counting_submit)

    # ── call 2: Maker submit with green bundle and concise summary (CHAOS-10 rejects blank summary) ──
    maker_res = json.loads(
        tools.hive_submit(
            {
                "scope_id": sid,
                "step_id": maker_step,
                "outcome": "done",
                "summary": "Verified green bundle changes.",
                "precomputed_verify_bundle": bundle,
                "verdict_data": "malformed container shape",
            },
            session_id="w-maker",
        )
    )
    assert maker_res.get("ok") is True, maker_res
    assert maker_res.get("error_code") is None
    assert maker_res.get("status") == "done"

    # ── call 3: Judge signs off with target='@lane' (unambiguous lane alias) ──
    judge_step = _seed_lane(
        conn,
        sid,
        "verifier-1",
        "verifier",
        "v-judge",
        packet={
            "objective": "Independently verify app.py against the spec",
            "project_root": str(project),
            "workstream": "core",
            "verify_of_step": maker_step,
            "precomputed_verify_bundle": bundle,
        },
    )
    judge_res = json.loads(
        tools.hive_submit(
            {
                "scope_id": sid,
                "step_id": judge_step,
                "target": "@lane",
                "outcome": "pass",
                "summary": "Verified the diff; unit tests green.",
            },
            session_id="v-judge",
        )
    )
    assert judge_res.get("ok") is True, judge_res
    assert judge_res.get("verdict") == "PASS"
    assert judge_res.get("error_code") is None
    # 1 launch + 1 maker submit + 1 judge submit <= 3 protocol calls, 0 rejections.
    assert protocol_calls == 2, call_log
    total_with_launch = protocol_calls + 1
    assert total_with_launch <= 3
    metrics = bus.scope_metrics(conn, sid, derive=False)
    assert int(metrics.get("submit_rejections") or 0) == 0


# ── 4. finops exact interval-union gap + token reconciliation ────────────────
def test_resumption_idle_gap_bounded_by_wall_under_overlapping_workers(env):
    conn = env.conn
    sid = "sw-finops-gap"
    bus.scope_open(
        conn,
        scope_id=sid,
        root_swarm_id=sid,
        owner_session="primary-x",
        tier="B",
        vision_anchor={"goal": "forensics"},
        loop_spec={},
    )
    # Overlapping parallel workers: [10,60] + [40,100] + [90,120] -> union 10..120 = 110s
    intervals = [
        {"start_ts": 10.0, "end_ts": 60.0},
        {"start_ts": 40.0, "end_ts": 100.0},
        {"start_ts": 90.0, "end_ts": 120.0},
    ]
    merged = bus.finops_merge_active_intervals(intervals)
    assert merged == [(10.0, 120.0)]
    assert bus.finops_union_active_seconds(intervals) == pytest.approx(110.0)
    bounded = bus.finops_bounded_idle_gap(intervals, 200.0)
    assert bounded["resumption_idle_gap_s"] == pytest.approx(90.0)
    assert 0.0 <= bounded["resumption_idle_gap_s"] <= bounded["scope_wall_s"]

    # Active union longer than wall (the v0.29 span bug): gap clamps to 0 and never exceeds wall.
    over = bus.finops_bounded_idle_gap([(0.0, 700.0), (100.0, 1200.0)], 1129.62)
    assert over["resumption_idle_gap_s"] == 0.0
    assert over["active_union_s"] == pytest.approx(1200.0)
    assert over["active_union_s"] > over["scope_wall_s"]
    assert over["resumption_idle_gap_s"] <= over["scope_wall_s"]

    # Recorded on the scope report: totals.resumption_idle_gap_s <= wall always.
    rec = bus.finops_record_active_spans(conn, sid, intervals, scope_wall_s=180.0)
    assert rec["ok"] is True, rec
    rep = bus.finops_scope_report(conn, sid)
    assert rep["totals"]["resumption_idle_gap_s"] == pytest.approx(70.0)
    assert rep["totals"]["resumption_idle_gap_s"] <= 180.0
    assert rep["span_diagnostics"]["scope_wall_s"] == pytest.approx(180.0)
    assert rep["span_diagnostics"]["active_union_s"] == pytest.approx(110.0)

    # Even repeated resumption records cannot push the total gap past wall - active.
    for _ in range(5):
        bus.finops_record_resumption_idle_gap(conn, sid, idle_gap_s=50.0, session_id="w-over")
    rep2 = bus.finops_scope_report(conn, sid)
    assert rep2["totals"]["resumption_idle_gap_s"] <= 180.0


def test_finops_token_role_buckets_sum_to_total_run_tokens(env):
    conn = env.conn
    sid = "sw-finops-tokens"
    bus.scope_open(
        conn,
        scope_id=sid,
        root_swarm_id=sid,
        owner_session="sess-primary",
        tier="B",
        vision_anchor={"goal": "tokens"},
        loop_spec={},
    )
    bus.finops_record_usage(conn, sid, "sess-primary", tokens_in=1000, tokens_out=200, role="primary", role_profile="primary")
    bus.finops_record_usage(conn, sid, "sess-coord", tokens_in=500, tokens_out=100, role="coordinator", role_profile="coordinator")
    bus.finops_record_usage(conn, sid, "sess-coder", tokens_in=2000, tokens_out=400, role="coder-1", role_profile="coder")
    bus.finops_record_usage(conn, sid, "sess-judge", tokens_in=300, tokens_out=60, role="verifier-1", role_profile="verifier")
    rep = bus.finops_scope_report(conn, sid)
    t = rep["totals"]
    total = int(t["total_tokens"])
    assert total == 4560
    buckets = (
        int(rep["primary_session_tokens"])
        + int(rep["coordinator_seat_tokens"])
        + int(rep["worker_seat_tokens"])
        + int(rep["judge_seat_tokens"])
    )
    assert buckets == total
    assert rep["primary_session_tokens"] == 1200
    assert rep["coordinator_seat_tokens"] == 600
    assert rep["worker_seat_tokens"] == 2400
    assert rep["judge_seat_tokens"] == 360
    totals_buckets = (
        int(t["primary_session_tokens"])
        + int(t["coordinator_seat_tokens"])
        + int(t["worker_seat_tokens"])
        + int(t["judge_seat_tokens"])
    )
    assert totals_buckets == total


# ── 5. invalid lease paths never bounce as invalid_param ─────────────────────
def test_lease_paths_with_unrelated_records_do_not_bounce_invalid_param(env):
    conn = env.conn
    sid = "sw-lease-paths"
    _open_lean_scope(conn, sid, env.project)
    bus.roster_upsert(conn, sid, "w-lease", role_name="builder-le", role_profile="coder", parent_session=f"primary-{sid}")
    step_id = bus.step_create(conn, sid, name="builder-le", role_profile="coder", lane_key="builder-le")
    bus.step_claim_cas(conn, sid, "w-lease", role_name="builder-le", lane_key="builder-le", step_id=step_id)

    res = json.loads(
        tools.hive_task(
            {
                "scope_id": sid,
                "action": "lease",
                "op": "renew",
                "paths": [{"cmd": "pytest", "exit_code": 0, "output_summary": "ok"}],
            },
            session_id="w-lease",
        )
    )
    assert res.get("error_code") != "invalid_param", res
    assert res.get("ok") is False and res.get("error_code") == "invalid_paths", res
    assert res.get("ignored")

    # Mixed list: valid path entries are still leased, junk entries are skipped safely.
    mixed = json.loads(
        tools.hive_task(
            {
                "scope_id": sid,
                "action": "lease",
                "op": "renew",
                "paths": ["src/app.py", {"cmd": "pytest", "exit_code": 0, "output_summary": "ok"}],
            },
            session_id="w-lease",
        )
    )
    assert mixed.get("ok") is True, mixed
    assert mixed.get("renewed") == ["src/app.py"]


# ── 6. planner verifier step resolves its verdict target from depends_on ─────
def test_judge_submit_resolves_target_from_dependency_step(env):
    conn, project = env.conn, env.project
    sid = "sw-judge-dep"
    _open_lean_scope(conn, sid, project)
    maker_step = _seed_lane(
        conn, sid, "builder-dep", "coder", "w-dep",
        packet={"objective": "Write app.py", "project_root": str(project), "workstream": "core"},
    )
    bus.step_mark_done(conn, sid, maker_step, status="done")
    bus.roster_upsert(conn, sid, "v-dep", role_name="verifier-dep", role_profile="verifier", parent_session=f"primary-{sid}", state="active")
    vstep = bus.step_create(
        conn, sid, name="verifier-dep", role_profile="verifier", lane_key="verifier-dep",
        depends_on=[maker_step],
        work_packet={"objective": "Verify app.py", "project_root": str(project), "workstream": "core"},
    )
    bus.step_claim_cas(conn, sid, "v-dep", role_name="verifier-dep", lane_key="verifier-dep", step_id=vstep)
    res = json.loads(
        tools.hive_submit(
            {
                "scope_id": sid,
                "step_id": vstep,
                "outcome": "pass",
                "summary": "Independently verified.",
                "evidence": ["python -m unittest -> OK (exit 0)"],
                "checks": [{"cmd": "python -m unittest", "exit_code": 0, "output_summary": "OK"}],
            },
            session_id="v-dep",
        )
    )
    assert res.get("ok") is True, res
    assert res.get("verdict") == "PASS"
    assert int(res.get("target_step_id") or res.get("step_id") or 0) == int(maker_step), res


# ── 7. check-record evidence dicts never bounce hive_submit as invalid_param ──
def test_submit_evidence_check_record_dicts_do_not_raise_invalid_param(env):
    conn, project = env.conn, env.project
    sid = "sw-ev-dict"
    _open_lean_scope(conn, sid, project)
    step = _seed_lane(
        conn, sid, "builder-ev", "coder", "w-ev",
        packet={"objective": "Write app.py", "project_root": str(project), "workstream": "core"},
    )
    res = json.loads(
        tools.hive_submit(
            {
                "scope_id": sid,
                "step_id": step,
                "outcome": "done",
                "summary": "Implemented app.py and tests.",
                "files": ["app.py"],
                "evidence": [{"cmd": "python -m unittest", "exit_code": 0, "output_summary": "OK"}],
                "checks": [{"cmd": "python -m unittest", "exit_code": 0, "output_summary": "OK"}],
            },
            session_id="w-ev",
        )
    )
    assert res.get("error_code") != "invalid_param", res
