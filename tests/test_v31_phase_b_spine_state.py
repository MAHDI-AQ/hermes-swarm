"""v0.31 Phase B tests — Core Execution Spine, RunnerState, Canonical Loader & Atomic Bus Mutators."""

from __future__ import annotations

import contextlib
import json
import logging
import sys
import threading
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from _kit import PKG, load

bus = load("bus")
loop_driver = load("loop_driver")
_bus = sys.modules[f"{PKG}._bus"]
_runner = sys.modules[f"{PKG}._runner"]
runner_state = load("_runner.state")
sync_baton = load("_runner.sync_baton")
parallel_verify = load("_runner.parallel_verify")
v30_contracts = load("_runner.v30_contracts")
topology_gate = load("_runner.topology_gate")
host_adapter = load("_runner.host_adapter")
outer_loop = load("_runner.outer_loop")
wake_steer = load("_runner.wake_steer")
tools = load("tools")
scope_tool = load("_tools.scope")
scope_lifecycle = load("_tools.scope_lifecycle")
watchdog_discovery = load("_watchdog.discovery")
watchdog_sweep = load("_watchdog.sweep")
watchdog_state = load("_watchdog.state")


class _FakeCtx:
    def __init__(self, cwd: str = "", config: dict | None = None) -> None:
        self._cwd = cwd
        self._config = dict(config or {})
        self.injected: list[tuple[str, str]] = []

    def session_cwd(self) -> str:
        return self._cwd

    def get_config(self, key: str, default=None):
        return self._config.get(key, default)

    def inject_message(self, content: str, *, session_key: str = "", **_kw) -> bool:
        self.injected.append((session_key, content))
        return True


@pytest.fixture()
def env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    proj = tmp_path / "proj"
    proj.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_SWARM_DATA_DIR", str(home / "plugin-data"))
    monkeypatch.setenv("HERMES_SWARM_DB_PATH", str(tmp_path / "phase_b.db"))
    for var in (
        "HERMES_SWARM_PROJECT_STORAGE",
        "HERMES_CONVERSATION_ID",
        "HERMES_SESSION_CONVERSATION_ID",
        "SWARM_WORKSPACE_ROOT",
        "HERMES_SESSION_CWD",
        "HERMES_SWARM_DB",
        "HERMES_SWARM_BUS_DB",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(proj)
    db = str(tmp_path / "phase_b.db")
    conn = bus.connect(db)
    sync_baton.reset_for_tests()
    try:
        yield SimpleNamespace(home=home, proj=proj, tmp=tmp_path, db=db, conn=conn)
    finally:
        sync_baton.reset_for_tests()
        with contextlib.suppress(Exception):
            bus.close_pooled(db)


def _open_scope(conn, sid: str, *, owner: str = "owner-pb", loop_spec: dict | None = None, tier: str = "B") -> dict:
    return bus.scope_open(
        conn,
        scope_id=sid,
        root_swarm_id=sid,
        owner_session=owner,
        tier=tier,
        vision_anchor={"goal": f"goal for {sid}"},
        loop_spec=loop_spec or {},
    )


# ── 1. Atomic Transactional JSON-Blob Mutators ───────────────────────────────


def test_scope_patch_loop_spec_merges_deletes_and_serializes_concurrently(env):
    sid = f"sw-patch-{uuid.uuid4().hex[:8]}"
    _open_scope(env.conn, sid, loop_spec={"keep": "orig", "drop_me": 123, "overwrite": "old"})

    # Re-exported on both _bus and bus facade
    assert callable(getattr(_bus, "scope_patch_loop_spec", None))
    assert callable(getattr(bus, "scope_patch_loop_spec", None))

    merged = bus.scope_patch_loop_spec(
        env.conn,
        sid,
        {"overwrite": "new", "added": True},
        delete_keys=("drop_me",),
    )
    assert merged["keep"] == "orig"
    assert merged["overwrite"] == "new"
    assert merged["added"] is True
    assert "drop_me" not in merged

    # Concurrent threads patching disjoint keys never clobber one another
    errors: list[Exception] = []

    def _worker(idx: int) -> None:
        c = bus.connect(env.db, pooled=False)
        try:
            bus.scope_patch_loop_spec(c, sid, {f"k_{idx}": idx})
        except Exception as exc:  # pragma: no cover
            errors.append(exc)
        finally:
            c.close()

    threads = [threading.Thread(target=_worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    assert not errors

    stored = json.loads((bus.scope_get(env.conn, sid) or {}).get("loop_spec_json") or "{}")
    assert stored["keep"] == "orig"
    for i in range(8):
        assert stored.get(f"k_{i}") == i


def test_step_patch_packet_merges_and_serializes_concurrently(env):
    sid = f"sw-pkt-{uuid.uuid4().hex[:8]}"
    _open_scope(env.conn, sid)
    step_id = bus.step_create(env.conn, sid, name="coder-1", role_profile="coder", work_packet={"objective": "orig"})

    assert callable(getattr(_bus, "step_patch_packet", None))
    assert callable(getattr(bus, "step_patch_packet", None))

    merged = bus.step_patch_packet(env.conn, sid, step_id, {"phase": "b"})
    assert merged["objective"] == "orig"
    assert merged["phase"] == "b"

    errors: list[Exception] = []

    def _worker(idx: int) -> None:
        c = bus.connect(env.db, pooled=False)
        try:
            bus.step_patch_packet(c, sid, step_id, {f"p_{idx}": idx})
        except Exception as exc:  # pragma: no cover
            errors.append(exc)
        finally:
            c.close()

    threads = [threading.Thread(target=_worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    assert not errors

    stored = json.loads((bus.step_get(env.conn, sid, step_id) or {}).get("work_packet_json") or "{}")
    assert stored["objective"] == "orig"
    for i in range(8):
        assert stored.get(f"p_{i}") == i


# ── 2. Eliminate Dual-Import Module Split-Brain ──────────────────────────────


def test_runner_submodules_register_phase_b_modules():
    mods = set(_runner._SUBMODULES)
    assert sync_baton in mods
    assert parallel_verify in mods
    assert topology_gate in mods
    assert host_adapter in mods


def test_sync_baton_state_unified_on_runner_state():
    st = runner_state.STATE
    assert sync_baton._REG_LOCK is st.sync_reg_lock
    assert sync_baton._SIGNALS is st.sync_signals
    assert sync_baton._PARK_REQUESTS is st.sync_park_requests
    assert sync_baton._ACTIVE_WAITS is st.sync_active_waits
    assert sync_baton._OUTER_ACTIVE is st.sync_outer_active
    assert sync_baton._PV_STATE is st.sync_pv_state

    # Mutations through sync_baton are visible on STATE and reset cleanly in-place
    sync_baton._ACTIVE_WAITS["sw-id-check"] = 1
    assert st.sync_active_waits.get("sw-id-check") == 1
    st.reset_sync_state()
    assert sync_baton._ACTIVE_WAITS == {}
    assert sync_baton._ACTIVE_WAITS is st.sync_active_waits


def test_parallel_verify_uses_canonical_v30_contracts_no_synthetic_copy():
    assert "_v30_contracts_pv" not in sys.modules
    assert parallel_verify.PrecomputedVerifyBundle is v30_contracts.PrecomputedVerifyBundle
    assert parallel_verify.ParallelVerifyPlan is v30_contracts.ParallelVerifyPlan
    b = parallel_verify.bundle_from_packet_fields({"builder_test_cmd": "pytest", "builder_test_rc": 0})
    assert isinstance(b, v30_contracts.PrecomputedVerifyBundle)


def test_outer_loop_topologies_loader_caches_canonically():
    m1 = outer_loop._topologies_module()
    m2 = outer_loop._topologies_module()
    assert m1 is not None
    assert m1 is m2


# ── 3. Unify Spine Ownership ─────────────────────────────────────────────────


def test_record_topology_telemetry_preserves_topology_gate_admission(env):
    sid = f"sw-adm-{uuid.uuid4().hex[:8]}"
    _open_scope(
        env.conn,
        sid,
        loop_spec={
            "topology": "sequential",
            "selected_topology": "sequential",
            "admission": {"tier": "tier_1", "max_workers": 1, "needs_coordinator": False},
        },
    )
    # 3 independent steps would make Wave 28.9 auto-selector prefer "parallel"
    s1 = bus.step_create(env.conn, sid, name="a", role_profile="coder")
    s2 = bus.step_create(env.conn, sid, name="b", role_profile="coder")
    s3 = bus.step_create(env.conn, sid, name="c", role_profile="coder")
    steps = [bus.step_get(env.conn, sid, i) for i in (s1, s2, s3)]
    outer_loop.record_topology_telemetry(env.conn, bus.scope_get(env.conn, sid), steps)

    # CriticalSteps telemetry IS still written to runtime_kv
    metrics = bus.runtime_kv_get(env.conn, sid, "scope_metrics", default={}) or {}
    assert metrics.get("total_steps") == 3.0
    assert metrics.get("critical_steps") == 1.0

    # loop_spec_json["topology"] is NOT overwritten because admission is present
    lp = json.loads((bus.scope_get(env.conn, sid) or {}).get("loop_spec_json") or "{}")
    assert lp["topology"] == "sequential"
    assert lp["admission"]["tier"] == "tier_1"


def test_launch_respects_tier2_max_workers_and_zero_unlimited(env, monkeypatch):
    # Create 5 disjoint subdirectories with files to trigger Tier-2 admission cleanly
    for i in range(5):
        d = env.proj / f"pkg_{i}"
        d.mkdir(parents=True, exist_ok=True)
        (d / "mod.py").write_text(f"VAL = {i}\n", encoding="utf-8")

    spawned_ids: list[int] = []

    def _fake_spawn(ctx, conn, scope_id, step_id, **_kw):
        spawned_ids.append(int(step_id))
        return {"ok": True, "launched": True, "step_id": int(step_id)}

    spawn_mod = load("_runner.spawn")
    monkeypatch.setattr(spawn_mod, "spawn_step", _fake_spawn)

    raw_steps = [
        {"name": f"worker-{i}", "role": "coder", "objective": f"work {i}", "paths": [f"pkg_{i}/mod.py"]}
        for i in range(5)
    ]

    # Case A: Real Tier-2 admission default (DEFAULT_MAX_TIER2_WORKERS=8) dispatches all 5 ready roots in parallel
    sid_def = f"sw-def-{uuid.uuid4().hex[:8]}"
    res_def = json.loads(
        tools.hive_scope(
            {
                "action": "launch",
                "scope_id": sid_def,
                "goal": "Parallel default Tier-2 cap",
                "project_root": str(env.proj),
                "needs_coordinator": False,
                "wait": False,
                "steps": raw_steps,
            },
            session_id="owner-def",
            ctx=_FakeCtx(str(env.proj)),
        )
    )
    assert res_def.get("ok") is True, res_def
    expected_def = min(len(raw_steps), topology_gate.DEFAULT_MAX_TIER2_WORKERS)
    assert len(spawned_ids) == expected_def
    assert len(res_def.get("dispatch", {}).get("dispatched_step_ids") or []) == expected_def

    # Case B: Tier-2 max_workers=2 -> caps initial ready spawns to 2
    orig_admit = topology_gate.admit_topology
    spawned_ids.clear()
    monkeypatch.setattr(
        topology_gate,
        "admit_topology",
        lambda **kw: orig_admit(**{**kw, "max_tier2_workers": 2}),
    )
    sid_cap = f"sw-cap-{uuid.uuid4().hex[:8]}"
    res_raw = tools.hive_scope(
        {
            "action": "launch",
            "scope_id": sid_cap,
            "goal": "Parallel bounded shards",
            "project_root": str(env.proj),
            "needs_coordinator": False,
            "wait": False,
            "steps": raw_steps,
        },
        session_id="owner-cap",
        ctx=_FakeCtx(str(env.proj)),
    )
    res = json.loads(res_raw)
    assert res.get("ok") is True, res
    assert len(spawned_ids) == 2
    assert len(res.get("dispatch", {}).get("dispatched_step_ids") or []) == 2

    # Case C: Tier-2 max_workers=0 (unlimited) -> spawns all 5 ready root steps
    spawned_ids.clear()
    monkeypatch.setattr(
        topology_gate,
        "admit_topology",
        lambda **kw: orig_admit(**{**kw, "max_tier2_workers": 0}),
    )
    sid_unlim = f"sw-unlim-{uuid.uuid4().hex[:8]}"
    res_raw2 = tools.hive_scope(
        {
            "action": "launch",
            "scope_id": sid_unlim,
            "goal": "Parallel unlimited shards",
            "project_root": str(env.proj),
            "needs_coordinator": False,
            "wait": False,
            "steps": raw_steps,
        },
        session_id="owner-unlim",
        ctx=_FakeCtx(str(env.proj)),
    )
    res2 = json.loads(res_raw2)
    assert res2.get("ok") is True, res2
    assert len(spawned_ids) == 5


def test_baton_dispatch_verifier_consults_short_circuit_for_probe_and_tamper(env, monkeypatch):
    sid = f"sw-sc-{uuid.uuid4().hex[:8]}"
    _open_scope(env.conn, sid, loop_spec={"project_root": str(env.proj), "chore_sweep": False})
    step_id = bus.step_create(env.conn, sid, name="coder", role_profile="coder", work_packet={"objective": "build"})
    bus.step_mark_done(env.conn, sid, step_id, status="done")

    retry_calls: list[tuple[int, str, str]] = []
    spawn_calls: list[int] = []

    monkeypatch.setattr(
        outer_loop,
        "_retry_or_freeze_coder",
        lambda ctx, conn, scope, tid, reason, **kw: (
            retry_calls.append((int(tid), str(reason), str(kw.get("failure_delta") or "")))
            or {"ok": True, "action": "retried_coder", "step_id": int(tid), "reason": reason}
        ),
    )
    monkeypatch.setattr(outer_loop, "spawn_step", lambda ctx, conn, scope_id, v_sid: spawn_calls.append(int(v_sid)) or {"ok": True})

    scope = bus.scope_get(env.conn, sid)
    step = bus.step_get(env.conn, sid, step_id)

    # 1. Obligation probe fails even though builder tests pass -> short-circuits straight to @coder
    probe_fail_bundle = v30_contracts.PrecomputedVerifyBundle(
        builder_test_cmd="pytest -q",
        builder_test_rc=0,
        builder_test_output="1 passed",
        obligation_script_path="/tmp/obligation_probe.py",
        obligation_rc=2,
        obligation_output="AssertionError: missing edge case",
    )
    monkeypatch.setattr(
        outer_loop,
        "_precompute_verifier_bundle",
        lambda *a, **kw: {"bundle": probe_fail_bundle, "fields": parallel_verify.bundle_to_packet_fields(probe_fail_bundle)},
    )
    r1 = outer_loop._baton_dispatch_verifier(_FakeCtx(str(env.proj)), env.conn, scope, sid, [step], [step])
    assert r1 is not None and r1.get("action") == "retried_coder"
    assert len(retry_calls) == 1 and retry_calls[0][1] == "obligation_probe_failed"
    assert r1["precomputed_verify"]["short_circuit_source"] == "obligation_probe"
    assert not spawn_calls

    # 2. Tamper warnings with passing tests -> does NOT short-circuit; dispatches @verifier
    tamper_bundle = v30_contracts.PrecomputedVerifyBundle(
        builder_test_cmd="pytest -q",
        builder_test_rc=0,
        builder_test_output="1 passed",
        tamper_warnings=("deleted assertion in tests/test_core.py",),
    )
    monkeypatch.setattr(
        outer_loop,
        "_precompute_verifier_bundle",
        lambda *a, **kw: {"bundle": tamper_bundle, "fields": parallel_verify.bundle_to_packet_fields(tamper_bundle)},
    )
    r2 = outer_loop._baton_dispatch_verifier(_FakeCtx(str(env.proj)), env.conn, scope, sid, [step], [step])
    assert r2 is not None and r2.get("action") == "baton_spawned_verifier"
    assert len(spawn_calls) == 1


def test_post_wave_chore_respects_chore_sweep_and_auto_format_opt_outs(env):
    (env.proj / "src").mkdir(parents=True, exist_ok=True)
    app_py = env.proj / "src" / "app.py"
    app_py.write_text("def run():\n    print('DEBUG value', 1)\n    return 1\n", encoding="utf-8")

    # Case A: chore_sweep=False in loop_spec skips post-wave chore sweep
    sid1 = f"sw-chore1-{uuid.uuid4().hex[:8]}"
    _open_scope(env.conn, sid1, loop_spec={"project_root": str(env.proj), "chore_sweep": False})
    st1 = bus.step_create(env.conn, sid1, name="research", role_profile="researcher", work_packet={"project_root": str(env.proj)})
    bus.step_mark_done(env.conn, sid1, st1, status="done")
    res1 = outer_loop.on_step_completed(_FakeCtx(str(env.proj)), env.conn, sid1, st1)
    assert res1.get("ok") is True
    assert "chore" not in res1
    assert "DEBUG value" in app_py.read_text(encoding="utf-8")

    # Case B: auto_format=False in ctx config skips post-wave chore sweep
    sid2 = f"sw-chore2-{uuid.uuid4().hex[:8]}"
    _open_scope(env.conn, sid2, loop_spec={"project_root": str(env.proj)})
    st2 = bus.step_create(env.conn, sid2, name="research", role_profile="researcher", work_packet={"project_root": str(env.proj)})
    bus.step_mark_done(env.conn, sid2, st2, status="done")
    res2 = outer_loop.on_step_completed(_FakeCtx(str(env.proj), config={"auto_format": False}), env.conn, sid2, st2)
    assert res2.get("ok") is True
    assert "chore" not in res2
    assert "DEBUG value" in app_py.read_text(encoding="utf-8")


def test_verified_close_paths_share_cleanup_side_effects(env, monkeypatch):
    calls: dict[str, list] = {"cancel": [], "landing": [], "notify": [], "wake": []}

    monkeypatch.setattr(
        outer_loop,
        "cancel_resumption_retries",
        lambda **kw: calls["cancel"].append(kw),
    )
    monkeypatch.setattr(
        outer_loop,
        "_load_record_scope_git_landing",
        lambda: (lambda conn, scope_id, **kw: calls["landing"].append((scope_id, kw)) or {"ok": True}),
    )
    orig_notify = sync_baton.notify_scope_state_changed
    monkeypatch.setattr(
        sync_baton,
        "notify_scope_state_changed",
        lambda scope_id="", *, reason="": (calls["notify"].append((scope_id, reason)), orig_notify(scope_id, reason=reason))[1],
    )
    monkeypatch.setattr(
        outer_loop,
        "notify_owner_or_wake",
        lambda *a, **kw: calls["wake"].append((a, kw)) or {"ok": True, "woke": True},
    )

    # 1. _p3_finalize_verified_close triggers shared cleanup (cancel, landing when SHA exists, notify)
    sid_p3 = f"sw-p3-{uuid.uuid4().hex[:8]}"
    _open_scope(env.conn, sid_p3, loop_spec={"project_root": str(env.proj)})
    bus.runtime_kv_set(env.conn, sid_p3, "landed_sha", "deadbeef" * 5)
    st_p3 = bus.step_create(env.conn, sid_p3, name="coder", role_profile="coder")
    bus.step_mark_done(env.conn, sid_p3, st_p3, status="done")
    bus.artifact_add(env.conn, sid_p3, "verifier-1", "v1", "verdict", "PASS", meta={"verdict": "PASS"}, step_id=st_p3, attempt=1)
    res_p3 = outer_loop._p3_finalize_verified_close(_FakeCtx(str(env.proj)), env.conn, bus.scope_get(env.conn, sid_p3), verified_step_id=st_p3)
    assert res_p3 is not None and res_p3.get("action") == "p3_verified_close"
    assert any(c.get("scope_id") == sid_p3 for c in calls["cancel"])
    assert any(sid == sid_p3 and kw.get("landed_sha") == "deadbeef" * 5 for sid, kw in calls["landing"])
    assert any(sid == sid_p3 and reason == "scope_closed" for sid, reason in calls["notify"])

    # 2. _baton_verified_close gates Primary resume when sync_wait_active(scope_id) is True
    calls["cancel"].clear()
    calls["landing"].clear()
    calls["notify"].clear()
    calls["wake"].clear()
    sid_b = f"sw-baton-{uuid.uuid4().hex[:8]}"
    _open_scope(env.conn, sid_b, loop_spec={"project_root": str(env.proj), "chore_sweep": False})
    st_b = bus.step_create(env.conn, sid_b, name="coder", role_profile="coder")
    bus.step_mark_done(env.conn, sid_b, st_b, status="done")
    bus.artifact_add(env.conn, sid_b, "verifier-1", "v1", "verdict", "PASS", meta={"verdict": "PASS"}, step_id=st_b, attempt=1)
    monkeypatch.setattr(
        outer_loop,
        "_baton_integrate_scope_worktrees",
        lambda conn, sc_id, **kw: {"ok": True, "landed_sha": "cafe1234" * 5, "base_sha": "00001111" * 5},
    )
    sync_baton._ACTIVE_WAITS[sid_b] = 1
    try:
        res_b = outer_loop._baton_verified_close(_FakeCtx(str(env.proj)), env.conn, bus.scope_get(env.conn, sid_b), verified_step_id=st_b)
    finally:
        sync_baton.reset_for_tests()
    assert res_b is not None and res_b.get("closed") is True
    assert res_b.get("primary_resumed") is False
    assert not calls["wake"]
    assert any(c.get("scope_id") == sid_b for c in calls["cancel"])
    assert any(sid == sid_b and kw.get("landed_sha") == "cafe1234" * 5 for sid, kw in calls["landing"])
    assert any(sid == sid_b and reason == "scope_closed" for sid, reason in calls["notify"])

    # 3. sync_baton fallback close also calls shared cleanup helpers
    calls["cancel"].clear()
    calls["notify"].clear()
    sid_fb = f"sw-fb-{uuid.uuid4().hex[:8]}"
    _open_scope(env.conn, sid_fb, loop_spec={"project_root": str(env.proj)})
    st_fb = bus.step_create(env.conn, sid_fb, name="research", role_profile="researcher")
    bus.step_mark_done(env.conn, sid_fb, st_fb, status="done")
    sig = sync_baton._signal_for(sid_fb)
    eval_state = {"started_mono": time.monotonic(), "empty_open_since": time.monotonic() - 5.0}
    out_fb = sync_baton._evaluate(_FakeCtx(str(env.proj)), env.conn, sid_fb, sig, eval_state, rev=1, allow_drive=False)
    assert out_fb is not None and out_fb.get("status") == "closed"
    assert any(c.get("scope_id") == sid_fb for c in calls["cancel"])
    assert any(sid == sid_fb and reason == "scope_closed" for sid, reason in calls["notify"])


def test_wake_steer_and_watchdog_s2_gate_primary_on_sync_wait_active(env, monkeypatch):
    sid = f"sw-gate-{uuid.uuid4().hex[:8]}"
    _open_scope(env.conn, sid, owner="primary-owner", loop_spec={"project_root": str(env.proj)})
    # Age scope and step timestamps past grace + all_parked_stale_s so S2 would otherwise fire
    old_ts = time.time() - 600.0
    st = bus.step_create(env.conn, sid, name="coder", role_profile="coder")
    bus.step_mark_done(env.conn, sid, st, status="done")
    env.conn.execute("UPDATE scopes SET created_ts=? WHERE scope_id=?", (old_ts, sid))
    env.conn.execute("UPDATE steps SET started_ts=?, ended_ts=? WHERE scope_id=? AND step_id=?", (old_ts, old_ts, sid, st))
    env.conn.commit()

    notified: list[tuple[str, str]] = []
    orig_notify = sync_baton.notify_scope_state_changed
    monkeypatch.setattr(
        sync_baton,
        "notify_scope_state_changed",
        lambda scope_id="", *, reason="": (notified.append((scope_id, reason)), orig_notify(scope_id, reason=reason))[1],
    )

    wake_calls: list[Any] = []
    monkeypatch.setattr(wake_steer, "notify_owner_or_wake", lambda *a, **kw: wake_calls.append(a) or {"ok": True, "woke": True})

    sync_baton._ACTIVE_WAITS[sid] = 1
    try:
        # 1. wake_steer.resume_coordinator_after_seat skips Primary wake when sync_wait_active
        res_ws = wake_steer.resume_coordinator_after_seat(
            env.conn,
            sid,
            sid,
            seat_session="coder-sess",
            seat_name="coder",
            status="done",
            summary="finished",
            ctx=_FakeCtx(str(env.proj)),
        )
        assert res_ws.get("woke") is False
        assert res_ws.get("skipped") == "sync_wait_active"
        assert not wake_calls
        assert any(s == sid and r == "seat_finished" for s, r in notified)

        # 2. _watchdog/sweep.py S2 skips Primary nudge when sync_wait_active
        notified.clear()
        ctx = _FakeCtx(str(env.proj))
        acts = watchdog_sweep.run_once(env.conn, ctx=ctx, now=time.time(), runtime_snapshot={}, live_activity={})
        assert not [a for a in acts if a.get("rule") in ("all_parked_scope_ready", "all_parked_stranded_steps")]
        assert not ctx.injected
        assert any(s == sid for s, _ in notified)
    finally:
        sync_baton.reset_for_tests()


def test_watchdog_revive_uses_run_immediate_and_notifies_baton(env, monkeypatch):
    sid = f"sw-rev-{uuid.uuid4().hex[:8]}"
    _open_scope(env.conn, sid, loop_spec={"project_root": str(env.proj)})
    step_id = bus.step_create(env.conn, sid, name="coder", role_profile="coder")
    old_ts = time.time() - 300.0
    env.conn.execute(
        "UPDATE steps SET status='waiting', child_session='dead-sess', started_ts=?, ended_ts=? WHERE scope_id=? AND step_id=?",
        (old_ts, old_ts, sid, step_id),
    )
    env.conn.commit()

    imm_calls = {"n": 0}
    orig_imm = bus._run_immediate

    def _spy_imm(conn, fn, *a, **kw):
        imm_calls["n"] += 1
        return orig_imm(conn, fn, *a, **kw)

    monkeypatch.setattr(bus, "_run_immediate", _spy_imm)

    notified: list[tuple[str, str]] = []
    orig_notify = sync_baton.notify_scope_state_changed
    monkeypatch.setattr(
        sync_baton,
        "notify_scope_state_changed",
        lambda scope_id="", *, reason="": (notified.append((scope_id, reason)), orig_notify(scope_id, reason=reason))[1],
    )

    revived = watchdog_discovery.revive_stranded_waiting(
        env.conn,
        ctx=_FakeCtx(str(env.proj)),
        now_ts=time.time(),
        rt={},
        act_map={},
    )
    assert len(revived) == 1
    assert revived[0]["step_id"] == step_id
    assert imm_calls["n"] >= 1
    assert any(s == sid and r == "watchdog_revived_step" for s, r in notified)


# ── 4. Logged Failure Seams (No Silent suppress(Exception)) ──────────────────


def test_critical_spine_seams_log_warnings_instead_of_silent_suppress(env, monkeypatch, caplog):
    caplog.set_level(logging.WARNING)

    # 1. admit_topology failure logs warning, handler still returns safely
    monkeypatch.setattr(topology_gate, "admit_topology", lambda **kw: (_ for _ in ()).throw(RuntimeError("boom-admit")))
    contract = scope_tool._resolve_launch_contract({"goal": "test"}, str(env.proj))
    assert isinstance(contract, dict)
    assert any("admit_topology failed" in rec.getMessage() for rec in caplog.records)

    # 2. begin_outer_step / end_outer_step failures log warning, on_step_completed does not raise
    caplog.clear()
    sid = f"sw-log-{uuid.uuid4().hex[:8]}"
    _open_scope(env.conn, sid, loop_spec={"project_root": str(env.proj), "chore_sweep": False})
    st = bus.step_create(env.conn, sid, name="coder", role_profile="coder")
    monkeypatch.setattr(sync_baton, "begin_outer_step", lambda _s: (_ for _ in ()).throw(RuntimeError("boom-begin")))
    monkeypatch.setattr(sync_baton, "end_outer_step", lambda _s: (_ for _ in ()).throw(RuntimeError("boom-end")))
    res = outer_loop.on_step_completed(_FakeCtx(str(env.proj)), env.conn, sid, st)
    assert isinstance(res, dict)
    msgs = [rec.getMessage() for rec in caplog.records]
    assert any("begin_outer_step failed" in m for m in msgs)
    assert any("end_outer_step failed" in m for m in msgs)

    # 3. _pod_b_launch_seams failure logs warning, run_scope_until_settled_or_blocked still returns cleanly
    caplog.clear()
    monkeypatch.setattr(
        sync_baton,
        "_pod_b_launch_seams",
        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("boom-pod-b")),
    )
    bus.scope_close(env.conn, sid, "owner", force=True)
    out = sync_baton.run_scope_until_settled_or_blocked(_FakeCtx(str(env.proj)), env.conn, sid)
    assert out.get("status") == "closed"
    assert any("_pod_b_launch_seams failed" in rec.getMessage() for rec in caplog.records)
