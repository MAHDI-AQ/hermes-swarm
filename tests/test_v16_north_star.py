"""v16.0.0 North-Star ADE Suite — Root-First Toolsets, Warm Teammates, Scratch Isolation & Board Bloat Control.

Exercises every v16.0.0 invariant inside isolated temporary HERMES_HOME sandboxes with zero
mutations to live Hermes stores:
  1. Root-first _parent_enabled_toolsets (critic/verifier/designer/researcher keep vision/browser/web
     under @coordinator), blind_visual_verdict gate rejecting "no vision tool" PASS when screenshots exist.
  2. Warm teammate reassignment (hive_spawn reusing done/dormant child_session with attempt += 1),
     dormant-on-close vs retired-on-cancel/retire, wake coalescing (< 3.0s), and _ActivityIsolatedParentProxy
     isolating child _Heartbeat from Primary's _last_activity_* / ROOT_SID.
  3. fact_put key upsert, batch hive_scope(action='retire', targets=[...]|target='all_settled'),
     claim auto-release on hive_submit(done), active_unsubmitted_work close guard, coalesced
     single-message multi-target verdicts, retired-addressee hive_post hint, and canonical
     bus.is_session_authorized_for_scope delegation.
  4. MSYS /c/... own-scratch normalization vs foreign scratch/.db block, <HERMES_HOME>/tools/
     read-only allowance vs mutation/traversal block, verifier/critic own-scratch write & attachment
     allowance vs workspace write block, own-scratch evidence preservation vs compound mutation
     invalidation, and role-aware delegate_task error copy (hive_post, NOT hive_spawn).
  5. board_state.py compact claims_summary (max 12), 30-evidence artifacts cap preserving 100%
     deliverables/images/notes/verdicts, dormant display/triage mapping, cache_hit_pct,
     compile_work_packet hive_* cheat-sheet + facts + file-tree index (omitted when is_blinded=True),
     and SKILL.md doc-drift / 16.0.0 lockstep hygiene.
"""

from __future__ import annotations

import base64
import contextlib
import json
import re
import sqlite3
import sys
import time
import weakref
from pathlib import Path
from types import SimpleNamespace

import pytest
import os
from _kit import canonical_version, find_hermes_agent_dir, load

init = load("__init__")
bus = load("bus")
tools = load("tools")
schemas = load("schemas")
loop_driver = load("loop_driver")
policies = load("policies")
watchdog = load("watchdog")
board_state = load("board_state")
plugin_api = load("dashboard.plugin_api")

REPO_ROOT = Path(__file__).resolve().parent.parent
PLUGIN_DIR = REPO_ROOT
DESKTOP_DIR = REPO_ROOT / "desktop"
HERMES_AGENT_DIR = find_hermes_agent_dir()

_TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII="
)


def _clear_runtime_state() -> None:
    for lock_attr, col_attr in (
        ("LIVE_ACTIVITY_LOCK", "LIVE_ACTIVITY"),
        ("_LIVE_LOCK", "LIVE_ACTIVITY"),
        ("_REARM_LOCK", "_REARM_QUEUE"),
        ("_REARM_LOCK", "_REARM"),
        ("_TERMINAL_LOCK", "_TERMINAL_OUTPUTS"),
        ("_STREAK_LOCK", "_FAILURE_STREAK"),
        ("_STREAK_LOCK", "_CONSEC_ERR"),
        ("_TIP_ALIAS_LOCK", "_TIP_ALIAS_MAP"),
        ("_TIP_ALIAS_LOCK", "_TIP_ALIASES"),
        ("_GIT_SHA_LOCK", "_GIT_SHA_CACHE"),
        ("_SPAWN_CTX_LOCK", "_SPAWN_CONTEXT"),
        ("_NON_SWARM_LOCK", "_NON_SWARM_SEEN"),
        ("_OPT_IN_LOCK", "_LIVE_LLM_SESSIONS"),
        ("_OPT_IN_LOCK", "_SWARM_OPT_IN_SESSIONS"),
        ("_OPT_IN_LOCK", "_SLASH_OPT_IN_SESSIONS"),
        ("_OPT_IN_LOCK", "_OPT_OUT_SESSIONS"),
        ("_OPT_IN_LOCK", "_SWARM_DISCOVERY_SESSIONS"),
        ("_OPT_IN_LOCK", "_TURN_STATUS_ONLY_SESSIONS"),
        ("_OPT_IN_LOCK", "_STICKY_PROMPT_MODE"),
        ("_ROLE_HINT_LOCK", "_ROLE_HINT_QUEUE"),
        ("_REPLAY_LOCK", "_REPLAY_COOLDOWN"),
        ("_SEEN_STEER_LOCK", "_SEEN_STEERS"),
        ("_SEEN_STEER_LOCK", "_FINAL_NOTICES_DELIVERED"),
        ("_RECENT_SWARM_LOCK", "_RECENT_SWARM_SESSIONS"),
        ("_TITLED_PASTE_LOCK", "_TITLED_PASTE_SESSIONS"),
        ("_SESSION_COORDS_LOCK", "_SESSION_COORDS"),
        ("_SESSION_COORDS_LOCK", "_SESSION_KEY_TO_IDS"),
        ("_SETTLE_LOCK", "_SETTLED_TIMERS"),
        ("_TURN_MUT_LOCK", "_TURN_MUTATED"),
    ):
        lock = getattr(init, lock_attr, None)
        coll = getattr(init, col_attr, None)
        if lock is not None and coll is not None:
            with lock:
                coll.clear()


class _V16FakeCtx:
    def __init__(self, cwd: Path, agent: object | None = None):
        self.cwd = str(cwd)
        self.agent = agent
        self.tools: list[dict] = []
        self.hooks: dict[str, object] = {}
        self.commands: dict[str, object] = {}
        self.injected: list[tuple[str, str]] = []
        self._seq = 0

    def register_tool(self, *, name, description="", parameters=None, handler=None, schema=None, **_kw):
        self.tools.append({"name": name, "description": description, "parameters": parameters, "schema": schema, "handler": handler})

    def register_hook(self, event, fn):
        self.hooks[event] = fn

    def register_command(self, name, fn, description="", **_kw):
        self.commands[name] = (fn, description)

    def register_skill(self, *_a, **_kw):
        return None

    def inject_message(self, session_id: str, text: str, **_kw) -> bool:
        self.injected.append((str(session_id), str(text)))
        return True

    def dispatch_tool(self, name: str, args: dict | None = None, *, session_id: str = "") -> str:
        payload = dict(args or {})
        self._seq += 1
        seq = self._seq
        if name == "delegate_task":
            tasks = payload.get("tasks") or []
            if len(tasks) > 1:
                return json.dumps([{"ok": True, "subagent_id": f"v16-sa-{seq}-{k}"} for k in range(len(tasks))])
            return json.dumps({"ok": True, "subagent_id": f"v16-sa-{seq}"})
        if name in tools.TOOL_HANDLERS:
            return tools.TOOL_HANDLERS[name](payload, session_id=session_id)
        return json.dumps({"ok": False, "error": f"unknown tool {name}"})


@pytest.fixture
def v16_env(tmp_path, monkeypatch):
    local_app = tmp_path / "LocalAppData"
    hh_dir = local_app / "hermes"
    hh_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCALAPPDATA", str(local_app))
    monkeypatch.setenv("HERMES_HOME", str(hh_dir))
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)
    monkeypatch.delenv("HERMES_SESSION_KEY", raising=False)
    monkeypatch.delenv("HERMES_SESSION_ID", raising=False)
    ws_dir = tmp_path / "workspace"
    ws_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(ws_dir)

    _clear_runtime_state()
    loop_driver.reset_runtime_for_start()
    ctx = _V16FakeCtx(cwd=ws_dir)
    init.register(ctx)
    tools.set_ctx(ctx)
    watchdog.set_plugin_ctx(ctx)

    yield hh_dir, ws_dir, ctx

    with contextlib.suppress(Exception):
        watchdog.stop(timeout_s=1.0)
    _clear_runtime_state()
    loop_driver.shutdown_runtime()
    loop_driver.reset_runtime_for_start()
    tools.set_ctx(None)
    watchdog.set_plugin_ctx(None)
    init._PLUGIN_CTX = None  # noqa: SLF001
    bus.close_and_checkpoint()


def _bootstrap_root_with_coord(
    ctx: _V16FakeCtx,
    monkeypatch: pytest.MonkeyPatch,
    *,
    owner_sess: str = "sess_v16_pri",
    coord_sess: str = "sess_v16_coord",
    goal: str = "Deliver v16 North-Star ADE",
) -> tuple[str, Path]:
    ctx.hooks["pre_llm_call"](
        session_id=owner_sess,
        user_message=f"/swarm {goal}",
        system_prompt="",
    )
    opened = json.loads(tools.hive_scope({"action": "open", "goal": goal}, session_id=owner_sess))
    assert opened["ok"] is True
    scope_id = opened["scope_id"]
    db_file = bus.db_path_for_owner(owner_sess)

    orig_spawn_step = loop_driver.spawn_step
    seq_i = [0]

    def _fake_coord_spawn(c, conn, sc_id, step_id, **kw):
        seq_i[0] += 1
        st = loop_driver._step_fetch(conn, sc_id, step_id) or {}  # noqa: SLF001
        ln = str(st.get("lane_key") or st.get("name") or "coordinator")
        role_p = str(kw.get("role_profile") or st.get("role_profile") or "coordinator")
        cs = coord_sess if role_p == "coordinator" else f"sess_{ln}_{step_id}"
        bus.roster_upsert(
            conn,
            sc_id,
            cs,
            subagent_id=f"sa-{seq_i[0]}",
            role_name=ln,
            role_profile=role_p,
            goal=str(kw.get("objective") or ""),
            allowed_paths=list(kw.get("allowed_paths") or []),
            state="active",
        )
        bus.step_claim_cas(conn, sc_id, cs, step_id=int(step_id))
        return {"ok": True, "scope_id": sc_id, "step_id": step_id, "lane_key": ln, "role_profile": role_p, "child_session": cs, "launched": True}

    monkeypatch.setattr(loop_driver, "spawn_step", _fake_coord_spawn)
    try:
        sp = json.loads(
            tools.hive_spawn(
                {"name": "coordinator", "role": "coordinator", "brief": "Plan and verify wave cleanly"},
                session_id=owner_sess,
            )
        )
        assert sp["ok"] is True and sp["launched"] is True
    finally:
        monkeypatch.setattr(loop_driver, "spawn_step", orig_spawn_step)
    return scope_id, db_file


def test_v16_root_first_toolsets_and_blind_visual_verdict_gate(v16_env, monkeypatch):
    """Root-first _parent_enabled_toolsets keeps vision/browser/web for QA roles; blind_visual_verdict blocks blind PASS."""
    _hh_dir, ws_dir, ctx = v16_env
    pri = "sess_v16_vis_pri"
    coord = "sess_v16_vis_coord"
    critic = "sess_v16_vis_critic"

    # Root agent has full capabilities; active @coordinator subagent stripped vision/browser/web
    class _AgentObj:
        def __init__(self, enabled_toolsets, _delegate_depth):
            self.enabled_toolsets = enabled_toolsets
            self._delegate_depth = _delegate_depth

    root_agent = _AgentObj(["file", "terminal", "vision", "browser", "web"], 0)
    coord_agent = _AgentObj(["swarm-leaf", "swarm-collab", "swarm-manage", "file", "terminal"], 1)
    ctx.agent = root_agent
    scope_id, db_file = _bootstrap_root_with_coord(ctx, monkeypatch, owner_sess=pri, coord_sess=coord)

    with loop_driver._ROOT_OWNERS_LOCK:  # noqa: SLF001
        loop_driver._ROOT_OWNERS[scope_id] = weakref.ref(root_agent)  # noqa: SLF001
    monkeypatch.setattr(loop_driver, "_get_active_subagent_parent", lambda: coord_agent)

    resolved = loop_driver._parent_enabled_toolsets(ctx, {}, root_swarm_id=scope_id)  # noqa: SLF001
    assert set(resolved) >= {"vision", "browser", "web"}
    for role_name, expected_extra in (
        ("critic", {"vision", "browser"}),
        ("verifier", {"vision", "browser"}),
        ("designer", {"vision", "browser"}),
        ("researcher", {"web"}),
    ):
        prof = policies.get_role_profile(role_name)
        eff_ts = policies.resolve_child_toolsets(prof, resolved)
        assert expected_extra <= set(eff_ts), f"{role_name} lost {expected_extra}: {eff_ts}"

    # blind_visual_verdict gate rejects PASS when screenshot artifacts exist and summary admits no vision
    shot = ws_dir / "ui_shot.png"
    shot.write_bytes(_TINY_PNG)
    conn = bus.connect(db_file)
    try:
        st_fe = bus.step_create(conn, scope_id, name="frontend", role_profile="coder", work_packet={"objective": "Build UI"})
        bus.roster_upsert(conn, scope_id, "sess_fe", subagent_id="sa-fe", role_name="frontend", role_profile="coder", state="active")
        bus.step_claim_cas(conn, scope_id, "sess_fe", step_id=int(st_fe))
        bus.step_submit(conn, scope_id, st_fe, "sess_fe", status="done", summary="UI built")
        st_cr = bus.step_create(conn, scope_id, name="ui-critic", role_profile="critic", work_packet={"objective": "Inspect UI"})
        bus.roster_upsert(conn, scope_id, critic, subagent_id="sa-cr", role_name="ui-critic", role_profile="critic", state="active")
        bus.step_claim_cas(conn, scope_id, critic, step_id=int(st_cr))
        bus.artifact_add(
            conn, scope_id, "sess_fe", "ui_shot.png", type_value="screenshot",
            meta={"path": str(shot)}, mime_type="image/png", step_id=int(st_fe), attempt=1,
        )
        bus.evidence_record(conn, scope_id, int(st_cr), 1, critic, "vision_analyze ui_shot.png", 0, git_tree_sha="sha-vis")
    finally:
        bus.close_pooled(db_file)

    blind_pass = json.loads(
        tools.hive_submit(
            {
                "outcome": "pass",
                "target": st_fe,
                "summary": "IMPORTANT CAVEAT: I have no vision tool in this session; passing from CSS inspection.",
            },
            session_id=critic,
        )
    )
    assert blind_pass["ok"] is False and blind_pass.get("error_code") == "blind_visual_verdict"

    # Real visual inspection PASS succeeds cleanly
    real_pass = json.loads(
        tools.hive_submit(
            {
                "outcome": "pass",
                "target": st_fe,
                "evidence": "vision_analyze ui_shot.png passed",
                "summary": "Inspected ui_shot.png via vision_analyze; contrast and layout verified cleanly.",
            },
            session_id=critic,
        )
    )
    assert real_pass["ok"] is True and real_pass["verdict"] == "PASS"


def test_v16_warm_reassignment_dormant_lifecycle_coalesce_and_heartbeat_proxy(v16_env, monkeypatch):
    """Warm reassignment increments attempt & keeps child_session; clean close -> dormant; wake coalesces; Heartbeat proxy isolates Primary."""
    _hh_dir, _ws_dir, ctx = v16_env
    pri = "sess_v16_warm_pri"
    coord = "sess_v16_warm_coord"
    backend = "sess_v16_warm_backend"

    scope_id, db_file = _bootstrap_root_with_coord(ctx, monkeypatch, owner_sess=pri, coord_sess=coord)

    # 1. Finish backend step -> dormant on clean close -> warm reassignment increments attempt=2 with same child_session
    conn = bus.connect(db_file)
    try:
        st1 = bus.step_create(conn, scope_id, name="backend", role_profile="coder", work_packet={"objective": "Build API", "allowed_paths": ["src/api/"]})
        bus.roster_upsert(conn, scope_id, backend, subagent_id="sa-be", role_name="backend", role_profile="coder", allowed_paths=["src/api/"], state="active")
        bus.step_claim_cas(conn, scope_id, backend, step_id=int(st1))
        bus.step_submit(conn, scope_id, st1, backend, status="done", summary="API v1 complete", evidence_refs=["pytest -q"])

        # Clean close sets non-retired roster rows to 'dormant' (not 'retired')
        st_ver = bus.step_create(conn, scope_id, name="qa", role_profile="verifier", work_packet={"objective": "Verify"})
        bus.roster_upsert(conn, scope_id, "sess_qa", subagent_id="sa-qa", role_name="qa", role_profile="verifier", state="active")
        bus.step_claim_cas(conn, scope_id, "sess_qa", step_id=int(st_ver))
    finally:
        bus.close_pooled(db_file)

    ver_res = json.loads(
        tools.hive_submit({"outcome": "pass", "target": st1, "evidence": "pytest passed", "summary": "Verified"}, session_id="sess_qa")
    )
    assert ver_res["ok"] is True

    closed = json.loads(tools.hive_scope({"action": "close", "summary": "Wave 1 shipped"}, session_id=coord))
    assert closed["ok"] is True and closed["verified"] is True

    conn = bus.connect(db_file)
    try:
        assert bus.member_row(conn, scope_id, backend)["state"] == "dormant"

        # Reopen -> un-dormant coordinator -> warm reassign backend via hive_spawn
        reopened = bus.scope_reopen(conn, scope_id, reopened_by=pri, reason="Add pagination")
        assert reopened["ok"] is True
        assert bus.member_row(conn, scope_id, coord)["state"] == "waiting"
    finally:
        bus.close_pooled(db_file)

    wakes: list[tuple[str, str]] = []
    monkeypatch.setattr(
        loop_driver,
        "wake_teammate",
        lambda r_id, sc_id, cs, txt, **_kw: wakes.append((cs, txt)) or {"ok": True, "woken": True, "method": "steer"},
    )
    warm_sp = json.loads(
        tools.hive_spawn(
            {"name": "backend", "role": "coder", "brief": "Add cursor pagination", "paths": ["src/pagination.py"]},
            session_id=coord,
        )
    )
    assert warm_sp["ok"] is True and warm_sp.get("warm_reassigned") is True and warm_sp["wave_num"] == 2 and warm_sp["attempt"] == 1
    assert wakes and wakes[-1][0] == backend
    conn = bus.connect(db_file)
    try:
        m_row = bus.member_row(conn, scope_id, backend)
        assert m_row is not None and m_row["state"] in ("active", "waiting") and m_row["stopped_ts"] is None and m_row["child_session"] == backend
        assert "src/pagination.py" in json.loads(m_row.get("allowed_paths_json") or "[]")

        # Cancel marks retired (vs dormant on clean close)
        bus.scope_cancel(conn, scope_id, reason="Test cancel")
        assert bus.member_row(conn, scope_id, backend)["state"] == "retired"
    finally:
        bus.close_pooled(db_file)

    # 2. Wake coalescing (< 3.0s)
    assert loop_driver.WAKE_COALESCE_WINDOW_S == 3.0
    conn = bus.connect(db_file)
    try:
        loop_driver._record_recent_wake(scope_id, backend, ticket=42)  # noqa: SLF001
        assert loop_driver._should_coalesce_recent_wake(conn, scope_id, backend, ticket=42) is True  # noqa: SLF001
        assert loop_driver._should_coalesce_recent_wake(conn, scope_id, backend, ticket=99) is False  # noqa: SLF001
    finally:
        bus.close_pooled(db_file)

    # 3. _ActivityIsolatedParentProxy isolates child _Heartbeat from Primary's _last_activity_* & ROOT_SID
    persist_calls: list[str] = []
    parent_agent = SimpleNamespace(
        _last_activity_ts=123.0,
        _last_activity_desc="primary_idle",
        _last_activity_provenance="primary",
        _turn_liveness_abort_claim=False,
        _memory_manager="shared_mem",
        _persist_session_activity_if_due=lambda *a, **k: persist_calls.append("persisted"),
    )
    proxy = loop_driver._ActivityIsolatedParentProxy(parent_agent)  # noqa: SLF001
    proxy._touch_activity("delegate_task: child iteration 2/50", provenance="child", force_persist=True)
    proxy._persist_session_activity_if_due(force=True)
    proxy._turn_liveness_abort_claim = True
    assert parent_agent._last_activity_ts == 123.0
    assert parent_agent._last_activity_desc == "primary_idle"
    assert parent_agent._turn_liveness_abort_claim is False
    assert persist_calls == []
    assert proxy._memory_manager == "shared_mem"


def test_v16_fact_upsert_batch_retire_claim_release_guard_coalesce_and_auth(v16_env, monkeypatch):
    """Covers fact_put upsert, batch retire, claim auto-release, active_unsubmitted_work, coalesced verdicts, retired hint & canonical auth."""
    _hh_dir, ws_dir, ctx = v16_env
    pri = "sess_v16_ops_pri"
    coord = "sess_v16_ops_coord"
    coder1 = "sess_v16_ops_c1"
    coder2 = "sess_v16_ops_c2"
    ver = "sess_v16_ops_ver"

    scope_id, db_file = _bootstrap_root_with_coord(ctx, monkeypatch, owner_sess=pri, coord_sess=coord)

    # 1. fact_put supersedes case/namespace duplicates in place (1 active row)
    for ns, key, val in (("default", "python_runtime", "3.11"), ("env", "Python_Runtime", "3.12"), ("ops", "python_runtime", "3.14")):
        res = json.loads(tools.hive_memory({"action": "store", "namespace": ns, "key": key, "value": val}, session_id=coord))
        assert res["ok"] is True
    conn = bus.connect(db_file)
    try:
        fact_res = bus.fact_query(conn, scope_id)
        active_facts = [f for f in (fact_res.get("facts") or []) if str(f.get("key") or "").strip().lower() == "python_runtime"]
        assert len(active_facts) == 1 and active_facts[0]["value"] == "3.14"

        # Setup coder1 (with write claim + unsubmitted deliverable), coder2 (done), verifier
        st1 = bus.step_create(conn, scope_id, name="api", role_profile="coder", work_packet={"objective": "Build API", "allowed_paths": ["src/api.py"]})
        bus.roster_upsert(conn, scope_id, coder1, subagent_id="sa-c1", role_name="api", role_profile="coder", allowed_paths=["src/api.py"], state="active")
        bus.step_claim_cas(conn, scope_id, coder1, step_id=int(st1))
        bus.claim_upsert(conn, scope_id, "src/api.py", coder1, ttl=600)
        bus.artifact_add(conn, scope_id, coder1, "wip.py", type_value="file", body="print('wip')", step_id=st1, attempt=1)

        st2 = bus.step_create(conn, scope_id, name="ui", role_profile="coder", work_packet={"objective": "Build UI", "allowed_paths": ["src/ui.py"]})
        bus.roster_upsert(conn, scope_id, coder2, subagent_id="sa-c2", role_name="ui", role_profile="coder", allowed_paths=["src/ui.py"], state="active")
        bus.step_claim_cas(conn, scope_id, coder2, step_id=int(st2))
        bus.step_submit(conn, scope_id, st2, coder2, status="done", summary="UI done")

        st_v = bus.step_create(conn, scope_id, name="qa", role_profile="verifier", work_packet={"objective": "Verify"})
        bus.roster_upsert(conn, scope_id, ver, subagent_id="sa-v", role_name="qa", role_profile="verifier", state="active")
        bus.step_claim_cas(conn, scope_id, ver, step_id=int(st_v))

        # Canonical auth matches across bus / tools / __init__
        assert bus.is_session_authorized_for_scope(conn, scope_id, coder1) is True
        assert tools._is_session_authorized_for_scope(conn, scope_id, coder1) is True  # noqa: SLF001
        assert init._is_session_authorized_for_scope(conn, scope_id, coder1) is True  # noqa: SLF001
        assert bus.is_session_authorized_for_scope(conn, scope_id, "sess_stranger") is False
    finally:
        bus.close_pooled(db_file)

    # 2. active_unsubmitted_work close guard refuses silent skip when coder1 has artifact without submit
    blocked_close = json.loads(tools.hive_scope({"action": "close", "summary": "Early close"}, session_id=coord))
    assert blocked_close["ok"] is False and blocked_close.get("error_code") == "active_unsubmitted_work"

    # 3. coder1 hive_submit(done) auto-releases write claim on src/api.py
    sub1 = json.loads(tools.hive_submit({"outcome": "done", "summary": "API done"}, session_id=coder1))
    assert sub1["ok"] is True
    conn = bus.connect(db_file)
    try:
        assert bus.open_claims(conn, scope_id) == []
    finally:
        bus.close_pooled(db_file)

    # 4. Multi-target verdict coalesces into 1 board verdict message covering both steps
    conn = bus.connect(db_file)
    try:
        before_verdicts = conn.execute("SELECT COUNT(*) FROM messages WHERE scope_id=? AND kind='verdict'", (scope_id,)).fetchone()[0]
    finally:
        bus.close_pooled(db_file)
    multi_v = json.loads(
        tools.hive_submit(
            {"outcome": "pass", "targets": [str(st1), str(st2)], "evidence": "pytest passed", "summary": "Verified api and ui cleanly"},
            session_id=ver,
        )
    )
    assert multi_v["ok"] is True and multi_v["verdict"] == "PASS"
    conn = bus.connect(db_file)
    try:
        after_verdicts = conn.execute("SELECT COUNT(*) FROM messages WHERE scope_id=? AND kind='verdict'", (scope_id,)).fetchone()[0]
        assert after_verdicts - before_verdicts == 1
    finally:
        bus.close_pooled(db_file)

    # 5. Batch retire (target='all_settled' on parked settled teammates + explicit targets=[...]) + retired addressee hint
    conn = bus.connect(db_file)
    try:
        conn.execute("UPDATE roster SET state='waiting' WHERE scope_id=? AND child_session IN (?, ?)", (scope_id, coder1, coder2))
        conn.commit()
    finally:
        bus.close_pooled(db_file)
    ret_all = json.loads(tools.hive_scope({"action": "retire", "target": "all_settled"}, session_id=coord))
    assert ret_all["ok"] is True and set(ret_all.get("retired") or []) >= {"api", "ui"}
    ret_explicit = json.loads(tools.hive_scope({"action": "retire", "targets": ["qa"]}, session_id=coord))
    assert ret_explicit["ok"] is True and "qa" in (ret_explicit.get("retired") or [])

    post_ret = json.loads(tools.hive_post({"to": "@ui", "message": "Follow-up ping"}, session_id=coord))
    assert post_ret["ok"] is False and "retired" in post_ret["error"].lower()


@pytest.mark.skipif(os.name != "nt", reason="MSYS /c/... path semantics are Windows-only")
def test_v16_msys_scratch_tools_dir_qa_own_scratch_and_delegate_copy(v16_env, monkeypatch):
    """MSYS /c/... own-scratch, <HERMES_HOME>/tools/ RO exemption, QA own-scratch writes/evidence & role-aware delegate_task copy."""
    hh_dir, ws_dir, ctx = v16_env
    pri = "sess_v16_grd_pri"
    coord = "sess_v16_grd_coord"
    ver = "sess_v16_grd_ver"
    coder = "sess_v16_grd_coder"

    scope_id, db_file = _bootstrap_root_with_coord(ctx, monkeypatch, owner_sess=pri, coord_sess=coord)
    conn = bus.connect(db_file)
    try:
        st_v = bus.step_create(conn, scope_id, name="qa", role_profile="verifier", work_packet={"objective": "Verify"})
        bus.roster_upsert(conn, scope_id, ver, subagent_id="sa-v", role_name="qa", role_profile="verifier", state="active")
        bus.step_claim_cas(conn, scope_id, ver, step_id=int(st_v))

        st_c = bus.step_create(conn, scope_id, name="coder", role_profile="coder", work_packet={"objective": "Code", "allowed_paths": ["src/"]})
        bus.roster_upsert(conn, scope_id, coder, subagent_id="sa-c", role_name="coder", role_profile="coder", allowed_paths=["src/"], state="active")
        bus.step_claim_cas(conn, scope_id, coder, step_id=int(st_c))
        bus.evidence_record(conn, scope_id, st_v, 1, ver, "pytest -q", 0, "tree-v")
    finally:
        bus.close_pooled(db_file)

    ver_scratch = Path(bus.scratch_root_for_owner(pri, scope_id)) / "qa"
    foreign_scratch = Path(bus.scratch_root_for_owner("sess_foreign_owner", "sw-foreign")) / "secret"
    ver_scratch.mkdir(parents=True, exist_ok=True)
    foreign_scratch.mkdir(parents=True, exist_ok=True)
    conn = bus.connect(db_file)
    try:
        conn.execute(
            "UPDATE steps SET work_packet_json=? WHERE scope_id=? AND step_id=?",
            (json.dumps({"objective": "Verify", "scratch_dir": str(ver_scratch)}), scope_id, int(st_v)),
        )
        conn.commit()
    finally:
        bus.close_pooled(db_file)

    # 1. MSYS /c/... path inside verifier's own scratch ALLOWED; foreign scratch & .db BLOCKED
    msys_own = init._to_msys_drive_path(str(ver_scratch / "probe.py"))  # noqa: SLF001
    if msys_own.startswith("/"):
        assert ctx.hooks["pre_tool_call"](tool_name="terminal", args={"command": f"ls '{msys_own}'"}, session_id=ver) is None
    msys_foreign = init._to_msys_drive_path(str(foreign_scratch / "secret.py"))  # noqa: SLF001
    blk_foreign = ctx.hooks["pre_tool_call"](tool_name="terminal", args={"command": f"cat '{msys_foreign}'"}, session_id=ver)
    assert isinstance(blk_foreign, dict) and blk_foreign.get("action") == "block"
    blk_db = ctx.hooks["pre_tool_call"](tool_name="terminal", args={"command": f"ls '{db_file}'"}, session_id=ver)
    assert isinstance(blk_db, dict) and blk_db.get("action") == "block"

    # 2. <HERMES_HOME>/tools/ read-only ALLOWED vs mutation / traversal BLOCKED
    tools_dir = hh_dir / "tools" / "python-3.11"
    tools_dir.mkdir(parents=True, exist_ok=True)
    assert ctx.hooks["pre_tool_call"](tool_name="terminal", args={"command": f'ls "{tools_dir}"'}, session_id=ver) is None
    blk_tools_mut = ctx.hooks["pre_tool_call"](tool_name="terminal", args={"command": f'rm -f "{tools_dir / "python.exe"}"'}, session_id=ver)
    assert isinstance(blk_tools_mut, dict) and blk_tools_mut.get("action") == "block"
    blk_tools_trav = ctx.hooks["pre_tool_call"](tool_name="terminal", args={"command": f'ls "{tools_dir}/../../plugin-data"'}, session_id=ver)
    assert isinstance(blk_tools_trav, dict) and blk_tools_trav.get("action") == "block"

    # 3. Verifier allow_scratch_write: own-scratch write & attachment ALLOWED; workspace write BLOCKED
    assert policies.get_role_profile("verifier").allow_scratch_write is True
    assert policies.get_role_profile("critic").allow_scratch_write is True
    assert policies.get_role_profile("researcher").allow_scratch_write is True

    own_probe = ver_scratch / "check_ui.png"
    # EL-02: read-only verifier IS allowed to write probes/reports inside its own scratch_dir
    # (allow_scratch_write=True); workspace writes below remain strictly BLOCKED.
    blk_ver_wf = ctx.hooks["pre_tool_call"](tool_name="write_file", args={"path": str(own_probe), "content": "probe"}, session_id=ver)
    assert blk_ver_wf is None, blk_ver_wf
    own_probe.write_bytes(_TINY_PNG)
    att_ok = json.loads(tools.hive_artifact({"action": "publish", "kind": "image", "path": str(own_probe)}, session_id=ver))
    assert att_ok["ok"] is True

    blk_ws = ctx.hooks["pre_tool_call"](tool_name="write_file", args={"path": str(ws_dir / "app.py"), "content": "x = 1"}, session_id=ver)
    assert isinstance(blk_ws, dict) and blk_ws.get("action") == "block"

    # 4. Own-scratch post_tool_call preserves passing evidence; compound workspace mutation invalidates it
    ctx.hooks["post_tool_call"](tool_name="write_file", args={"path": str(ver_scratch / "notes.py"), "content": "ok"}, session_id=ver)
    conn = bus.connect(db_file)
    try:
        ev = [a for a in bus.artifact_list(conn, scope_id, step_id=st_v, limit=10) if a.get("type") == "evidence"]
        assert ev and json.loads(ev[0]["meta_json"]).get("valid") is True
    finally:
        bus.close_pooled(db_file)

    ctx.hooks["post_tool_call"](
        tool_name="terminal",
        args={"command": f"sed -i 's/a/b/' src/app.py && echo ok > {ver_scratch / 'out.txt'}"},
        result={"output": "", "returncode": 0},
        session_id=ver,
    )
    conn = bus.connect(db_file)
    try:
        ev2 = [a for a in bus.artifact_list(conn, scope_id, step_id=st_v, limit=10) if a.get("type") == "evidence"]
        assert ev2 and json.loads(ev2[0]["meta_json"]).get("valid") is False
    finally:
        bus.close_pooled(db_file)

    # 5. Role-aware delegate_task refusal copy for leaf worker tells it hive_post (NOT hive_spawn)
    del_blk = ctx.hooks["pre_tool_call"](tool_name="delegate_task", args={"goal": "sub"}, session_id=coder)
    assert isinstance(del_blk, dict) and del_blk.get("action") == "block"
    assert "hive_post" in del_blk["message"] and "hive_spawn" not in del_blk["message"]


def test_v16_board_state_caps_work_packet_and_skill_lockstep(v16_env):
    """Covers board_state compact claims/30-evidence cap/dormant/cache_hit_pct, compile_work_packet cheat-sheet & skill lockstep."""
    hh_dir, ws_dir, _ctx = v16_env
    (ws_dir / "src").mkdir(parents=True, exist_ok=True)
    (ws_dir / "src" / "main.py").write_text("print('hi')\n", encoding="utf-8")

    pri = "sess_v16_bs_pri"
    coord = "sess_v16_bs_coord"
    coder = "sess_v16_bs_coder"
    scope_id = "sw-v16-bs"
    db_file = bus.db_path_for_owner(pri)

    conn = bus.connect(db_file)
    try:
        bus.scope_open(conn, root_swarm_id=scope_id, owner_session=pri, tier="B", vision_anchor="Scale test", scope_id=scope_id)
        bus.roster_upsert(conn, scope_id, coord, subagent_id="sa-c", role_name="coordinator", role_profile="coordinator", state="waiting")
        bus.roster_upsert(conn, scope_id, coder, subagent_id="sa-w", role_name="coder", role_profile="coder", state="dormant")
        st1 = bus.step_create(conn, scope_id, name="coder", role_profile="coder", work_packet={"objective": "Implement core"})
        bus.step_claim_cas(conn, scope_id, coder, step_id=int(st1))
        bus.fact_put(conn, scope_id, "test_cmd", "pytest -q", author_session=coord)
        for idx in range(16):
            bus.artifact_add(conn, scope_id, coder, f"report_{idx}.md", type_value="report", body=("Long deliverable " * 40), step_id=st1, attempt=1)
        for idx in range(42):
            bus.artifact_add(conn, scope_id, coder, f"ev_{idx}", type_value="evidence", body=f"ok-{idx}", step_id=st1, attempt=1)
        bus.artifact_add(
            conn, scope_id, coder, "shot.png", type_value="screenshot",
            meta={"path": str(ws_dir / "src" / "shot.png")}, mime_type="image/png", step_id=st1, attempt=1,
        )

        sdb = sqlite3.connect(str(hh_dir / "state.db"))
        try:
            sdb.execute("CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, model TEXT, tool_call_count INTEGER, input_tokens INTEGER, output_tokens INTEGER, cache_read_tokens INTEGER, cache_write_tokens INTEGER)")
            sdb.execute("CREATE TABLE IF NOT EXISTS messages (session_id TEXT, timestamp REAL)")
            sdb.execute("INSERT INTO sessions VALUES (?, 'gpt-5-codex', 10, 2000, 500, 8000, 0)", (coder,))
            sdb.commit()
        finally:
            sdb.close()

        payload = board_state.state_payload(conn, scope_id, viewer=pri, scope_id=scope_id)
    finally:
        bus.close_pooled(db_file)

    cs = payload["overview"]["claims_summary"]
    assert cs["deliverables_count"] == 17 and cs["deliverables_truncated"] is True and len(cs["deliverables"]) == 12
    assert all(len(d["summary"]) <= 160 for d in cs["deliverables"])
    ev_in_arts = [a for a in payload["artifacts"] if a.get("type") == "evidence"]
    report_in_arts = [a for a in payload["artifacts"] if a.get("type") == "report"]
    shot_in_arts = [a for a in payload["artifacts"] if a.get("type") == "screenshot"]
    assert len(ev_in_arts) == 30 and len(report_in_arts) == 16 and len(shot_in_arts) == 1

    m_coder = next(m for m in payload["members"] if m["name"] == "coder")
    assert m_coder["state"] == "dormant" and m_coder["display_state"] == "done"
    assert m_coder["activity_kind"] == "done" and m_coder["triage_tier"] == "settled"
    assert payload["overview"]["cache_hit_pct"] == 80.0

    # compile_work_packet includes hive_* cheat-sheet, facts, tree index, and omits tree when is_blinded=True
    conn = bus.connect(db_file)
    try:
        st_norm = bus.step_create(
            conn, scope_id, name="coder2", role_profile="coder",
            work_packet={"objective": "Implement core", "project_root": str(ws_dir), "scratch_dir": str(hh_dir / "scratch")},
        )
        st_blind = bus.step_create(
            conn, scope_id, name="breaker", role_profile="breaker",
            work_packet={"objective": "Adversarial audit", "project_root": str(ws_dir), "scratch_dir": str(hh_dir / "scratch"), "is_blinded": True},
        )
        normal_pkt = loop_driver.compile_work_packet(conn, scope_id, int(st_norm))
        blind_pkt = loop_driver.compile_work_packet(conn, scope_id, int(st_blind))
    finally:
        bus.close_pooled(db_file)
    assert "Do NOT call tool_search or tool_describe" not in normal_pkt and "test_cmd" in normal_pkt and "src/main.py" in normal_pkt
    assert "Scratch directory:" in blind_pkt and "src/main.py" not in blind_pkt

    # SKILL.md doc-drift & 16.0.0 lockstep hygiene
    swarm_txt = (PLUGIN_DIR / "skills" / "swarm" / "SKILL.md").read_text(encoding="utf-8")
    coop_txt = (PLUGIN_DIR / "skills" / "swarm-cooperation" / "SKILL.md").read_text(encoding="utf-8")
    assert "deliverable_kind" not in swarm_txt
    assert "hive_inbox(wait=" not in coop_txt
    ver = canonical_version()
    s_desc, s_fm = init._parse_skill_frontmatter(PLUGIN_DIR / "skills" / "swarm" / "SKILL.md")  # noqa: SLF001
    c_desc, c_fm = init._parse_skill_frontmatter(PLUGIN_DIR / "skills" / "swarm-cooperation" / "SKILL.md")  # noqa: SLF001
    assert s_fm.get("version") == ver and len(s_desc) <= 58
    assert c_fm.get("version") == ver and len(c_desc) <= 58
    assert init.VERSION == ver and bus.VERSION == ver
    assert f"PLUGIN_VERSION_FALLBACK = '{ver}'" in (DESKTOP_DIR / "plugin.js").read_text(encoding="utf-8")
