"""v27 Wave 3.4B — topologies, project shapes and workflows.

| id | boundary |
|---|---|
| TOPO-06 | a child scope's lanes merge onto the *parent* integrate branch; ``project_root`` is never mutated underneath sibling lanes |
| TOPO-07 | ``pause_step``/``resume_step`` persist in SQLite, release claims, hide the lane from readiness and are honoured by the runner and the close gate |
| TOPO-08 / FRIC-10 | a P3 pocket chains builder submit -> verifier on the builder's own tree -> verified close in three turns |
| TOPO-10 | built-in workflow templates (tdd, bugfix-fast, security-audit, map-reduce, race-best-of-3, research-brief) plus ``.swarm/workflows/*.yaml`` and ``launch workflow=`` |
| PROJ-02 | an unborn ``HEAD`` repo gets a shared baseline commit and a registered ``shadow_git`` repo |
| PROJ-07 | pre-launch tracked edits are copied into the lane and recorded as a ``human:external`` baseline |
| PROJ-09 | nested sub-repositories under an umbrella folder are detected and a lane is provisioned from its own subrepo |
| PROJ-10 | ``vendor``/``target``/``.gradle`` hydration and read-only ``.worktreeinclude`` test-env files |
"""

from __future__ import annotations

import json
import os
import stat
import time
from pathlib import Path
from typing import Any

import pytest

import _gitkit
from _kit import load

bus = load("bus")
tools = load("tools")
init = load("__init__")
loop_driver = load("loop_driver")
watchdog = load("watchdog")
discovery = load("_watchdog.discovery")
session_maps = load("_hooks.session_maps")
worktrees_git = load("_runner.worktrees_git")
outer_loop = load("_runner.outer_loop")
guard_paths = load("_guard.paths")


# --------------------------------------------------------------------------- #
# fixtures
# --------------------------------------------------------------------------- #
class _Ctx:
    """Minimal PluginContext stand-in: registers handlers and fakes host dispatch."""

    def __init__(self, cwd: Path | None = None) -> None:
        self._cwd = str(cwd or "")
        self.tools: list[dict] = []
        self.hooks: dict[str, object] = {}
        self.commands: dict[str, dict] = {}
        self.skills: dict[str, object] = {}
        self.prompt_sections: dict[str, object] = {}
        self.injected: list[tuple[str, str]] = []
        self.config: dict[str, str] = {"claims_enforce": "refuse"}
        self._seq = 0

    def session_cwd(self) -> str:
        return self._cwd

    def get_config(self, key: str, default=None):
        return self.config.get(key, default)

    def register_tool(self, *, name, toolset="", schema=None, handler=None, **_kw):
        self.tools.append({"name": name, "toolset": toolset, "schema": schema, "handler": handler})

    def register_hook(self, name, fn):
        self.hooks[name] = fn

    def register_command(self, name, fn, **kwargs):
        self.commands[name] = {"fn": fn, **kwargs}

    def register_skill(self, name, path):
        self.skills[name] = path

    def register_system_prompt_section(self, name, fn, **kwargs):
        self.prompt_sections[name] = fn

    def register_delegation_provider(self, provider):
        return None

    def on_unload(self, fn):
        return None

    def inject_message(self, content, *, session_key="", **_kw):
        self.injected.append((session_key, content))
        return True

    def dispatch_tool(self, name, args=None, *, session_id=""):
        self._seq += 1
        return json.dumps({"ok": True, "subagent_id": f"sa-w34-{self._seq}"})


@pytest.fixture()
def env(tmp_path, monkeypatch):
    """Bus-only environment: a private HERMES_HOME and one open connection."""
    home = tmp_path / "hermes_home"
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    for var in ("HERMES_SWARM_DB", "HERMES_SWARM_DB_PATH", "HERMES_SWARM_BUS_DB"):
        monkeypatch.delenv(var, raising=False)
    db = bus.db_path()
    conn = bus.connect(db, pooled=False)
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    try:
        yield {"db": db, "conn": conn, "home": home, "ws": ws}
    finally:
        try:
            conn.close()
        except Exception:
            pass
        bus.close_pooled(db)


@pytest.fixture()
def tool_env(tmp_path, monkeypatch):
    """Tool environment: registered ctx so ``hive_scope``/``hive_task`` can run."""
    home = tmp_path / "hermes_home"
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    for var in ("HERMES_SWARM_DB", "HERMES_SWARM_DB_PATH", "HERMES_SWARM_BUS_DB"):
        monkeypatch.delenv(var, raising=False)
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    monkeypatch.setattr(init, "_db_path", lambda: db)
    loop_driver.reset_runtime_for_start()
    watchdog.reset_state_for_tests()
    ws = tmp_path / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    ctx = _Ctx(cwd=ws)
    init.register(ctx)
    tools.set_ctx(ctx)
    watchdog.set_plugin_ctx(ctx)
    for sess in ("w34_pri", "w34_coord", "w34_worker", "w34_ver"):
        init.mark_swarm_opt_in(sess)
    conn = bus.connect(db)
    try:
        yield {"db": db, "conn": conn, "ctx": ctx, "ws": ws}
    finally:
        watchdog.stop(timeout_s=1.0)
        watchdog.reset_state_for_tests()
        loop_driver.shutdown_runtime()
        loop_driver.reset_runtime_for_start()
        tools.set_ctx(None)
        watchdog.set_plugin_ctx(None)
        init._PLUGIN_CTX = None  # noqa: SLF001
        bus.close_pooled(db)


def _open_scope(conn, scope_id: str, *, owner: str = "w34_pri", tier: str = "B", **kw: Any) -> None:
    bus.scope_open(
        conn,
        root_swarm_id=kw.pop("root_swarm_id", scope_id),
        scope_id=scope_id,
        owner_session=owner,
        tier=tier,
        vision_anchor={"goal": f"goal of {scope_id}"},
        **kw,
    )


def _step(conn, scope_id: str, name: str, *, role: str = "coder", **kw: Any) -> int:
    return int(bus.step_create(conn, scope_id, name=name, role_profile=role, lane_key=name, **kw))


def _status(conn, scope_id: str, step_id: int) -> str:
    row = bus.step_get(conn, scope_id, int(step_id)) or {}
    return str(row.get("status") or "")


def _packet(conn, scope_id: str, step_id: int) -> dict:
    row = bus.step_get(conn, scope_id, int(step_id)) or {}
    return json.loads(row.get("work_packet_json") or "{}")


# --------------------------------------------------------------------------- #
# TOPO-06 — child scopes integrate into the parent, never project_root
# --------------------------------------------------------------------------- #
def test_topo06_child_scope_integrate_targets_the_parent_branch(env):
    conn = env["conn"]
    _open_scope(conn, "sw-topo06-parent")
    _open_scope(conn, "sw-topo06-child", parent_scope_id="sw-topo06-parent", root_swarm_id="sw-topo06-parent")
    _open_scope(conn, "sw-topo06-sibling", parent_scope_id="sw-topo06-parent", root_swarm_id="sw-topo06-parent")
    _step(conn, "sw-topo06-parent", "parent-lane")

    child_plan = bus.scope_integrate_plan(conn, "sw-topo06-child")
    assert child_plan["ok"] is True
    assert child_plan["target"] == "parent_integrate"
    assert child_plan["integrate_scope_id"] == "sw-topo06-parent"
    assert child_plan["mutates_project_root"] is False
    assert "sw-topo06-sibling" in child_plan["siblings"]
    assert child_plan["parent_live_lanes"] == 1
    assert "parent integrate branch" in child_plan["reason"]

    parent_plan = bus.scope_integrate_plan(conn, "sw-topo06-parent")
    assert parent_plan["target"] == "own_integrate"
    assert parent_plan["integrate_scope_id"] == "sw-topo06-parent"
    assert parent_plan["mutates_project_root"] is True
    assert sorted(parent_plan["open_children"]) == ["sw-topo06-child", "sw-topo06-sibling"]
    assert parent_plan["blocked_by_open_children"] is True

    missing = bus.scope_integrate_plan(conn, "sw-topo06-absent")
    assert missing["ok"] is False and missing["error"] == "scope_not_found"


def test_topo06_child_lane_merges_onto_parent_integrate_worktree(env, tmp_path):
    conn = env["conn"]
    proj = tmp_path / "repo"
    base = _gitkit.init_repo(proj, files={"src/app.py": "VALUE = 1\n"})
    bus_root = tmp_path / "bus"
    bus_root.mkdir()
    _open_scope(conn, "sw-topo06-root")
    _open_scope(conn, "sw-topo06-kid", parent_scope_id="sw-topo06-root", root_swarm_id="sw-topo06-root")
    step_id = _step(conn, "sw-topo06-kid", "kid-lane")

    prov = worktrees_git.provision_worker_worktree(proj, bus_root, "sw-topo06-kid", "kid-lane", base)
    assert prov["ok"] is True and prov["mode"] == "worktree", prov
    wt = Path(prov["worktree_path"])
    (wt / "src" / "app.py").write_text("VALUE = 2\n", encoding="utf-8")

    res = worktrees_git.enqueue_and_rebase_worktree(
        conn,
        "sw-topo06-kid",
        step_id,
        "kid-lane",
        prov["branch_name"],
        prov["worktree_path"],
        str(proj),
        str(bus_root),
        base_sha=base,
    )
    assert res["ok"] is True and res["state"] == "merged", res
    # The child's work landed on the parent's integrate branch, not on project_root.
    assert res["integrate_branch"] == "swarm/sw-topo06-root/integrate"
    assert res["integrate_scope_id"] == "sw-topo06-root"
    assert res["integrate_target"] == "parent_integrate"
    assert res["mutates_project_root"] is False
    branches = _gitkit.git(proj, "branch", "--list", "swarm/*").stdout
    assert "sw-topo06-root/integrate" in branches
    assert "sw-topo06-kid/integrate" not in branches
    # project_root itself was never merged or committed into.
    head = _gitkit.git(proj, "rev-parse", "HEAD").stdout.strip()
    assert head == base
    assert _gitkit.git(proj, "status", "--porcelain").stdout.strip() == ""


# --------------------------------------------------------------------------- #
# TOPO-07 — pause / resume persisted in SQLite
# --------------------------------------------------------------------------- #
def test_topo07_pause_persists_status_and_resume_restores_it(env):
    conn = env["conn"]
    sid = "sw-topo07-a"
    _open_scope(conn, sid)
    step_id = _step(conn, sid, "parkable")
    assert [s["step_id"] for s in bus.step_ready(conn, sid)] == [step_id]

    paused = bus.step_pause(conn, sid, step_id, reason="waiting on prerequisite", actor_session="w34_coord")
    assert paused["ok"] is True and paused["status"] == "paused"
    assert paused["from_status"] == "pending"
    # Persisted in SQLite, not in a process map: a fresh read sees it.
    assert _status(conn, sid, step_id) == "paused"
    assert bus.step_is_paused(bus.step_get(conn, sid, step_id)) is True
    assert bus.paused_step_ids(conn, sid) == [step_id]
    assert _packet(conn, sid, step_id)["pause"]["reason"] == "waiting on prerequisite"
    # A paused step is never ready and never claimable.
    assert bus.step_ready(conn, sid) == []
    assert bus.step_claim_cas(conn, sid, "w34_worker", step_id=step_id) is None

    again = bus.step_pause(conn, sid, step_id)
    assert again["already"] is True and again["status"] == "paused"

    resumed = bus.step_resume(conn, sid, step_id, actor_session="w34_coord")
    assert resumed["resumed"] is True and resumed["status"] == "pending"
    assert _status(conn, sid, step_id) == "pending"
    assert bus.paused_step_ids(conn, sid) == []
    assert [s["step_id"] for s in bus.step_ready(conn, sid)] == [step_id]
    assert bus.step_resume(conn, sid, step_id)["already"] is True


def test_topo07_pause_active_step_releases_claims_and_refuses_submit(env):
    conn = env["conn"]
    sid = "sw-topo07-b"
    _open_scope(conn, sid)
    bus.roster_upsert(conn, sid, "w34_worker", role_name="api", role_profile="coder", parent_session="w34_coord")
    step_id = _step(conn, sid, "api")
    bus.step_claim_cas(conn, sid, "w34_worker", role_name="api", lane_key="api", step_id=step_id)
    bus.claim_upsert(conn, sid, "src/api.py", f"step:{step_id}")
    assert _status(conn, sid, step_id) == "active"

    paused = bus.step_pause(conn, sid, step_id, reason="insert migration first", actor_session="w34_coord")
    assert paused["from_status"] == "active"
    assert paused["released_claims"] == 1
    held = conn.execute(
        "SELECT COUNT(*) AS n FROM claims WHERE scope_id=? AND holder_session=?", (sid, f"step:{step_id}")
    ).fetchone()
    assert int(held["n"]) == 0

    with pytest.raises(ValueError, match="paused"):
        bus.step_submit(conn, sid, step_id, "w34_worker", "done", summary="too late")

    resumed = bus.step_resume(conn, sid, step_id)
    assert resumed["status"] == "active"  # restored losslessly, not reset to pending
    assert _status(conn, sid, step_id) == "active"


def test_topo07_scope_pause_parks_open_steps_and_keeps_manual_parks(env):
    conn = env["conn"]
    sid = "sw-topo07-c"
    _open_scope(conn, sid)
    manual = _step(conn, sid, "manual-park")
    auto = _step(conn, sid, "open-lane")
    bus.step_pause(conn, sid, manual, reason="operator decision")

    paused = bus.scope_pause(conn, sid, reason="nightly freeze", actor_session="w34_pri")
    assert paused["ok"] is True
    assert auto in paused["paused_step_ids"]
    assert manual not in paused["paused_step_ids"]  # already parked, not re-recorded
    assert bus.scope_is_paused(conn, sid) is True
    spec = json.loads((bus.scope_get(conn, sid) or {}).get("loop_spec_json") or "{}")
    assert spec["suspended"] is True and spec["suspend_reason"] == "nightly freeze"
    assert sorted(bus.paused_step_ids(conn, sid)) == sorted([manual, auto])

    resumed = bus.scope_resume(conn, sid, reason="thaw")
    assert resumed["suspended"] is False
    assert [r["step_id"] for r in resumed["resumed_steps"]] == [auto]
    assert bus.scope_is_paused(conn, sid) is False
    # The operator's own park survives the scope resume.
    assert _status(conn, sid, manual) == "paused"
    assert _status(conn, sid, auto) == "pending"


def test_topo07_runner_and_close_gate_honour_a_pause(env, monkeypatch):
    conn = env["conn"]
    sid = "sw-topo07-d"
    _open_scope(conn, sid)
    step_id = _step(conn, sid, "lane")
    bus.roster_upsert(conn, sid, "w34_worker", role_name="lane", role_profile="coder", parent_session="w34_coord")
    bus.step_claim_cas(conn, sid, "w34_worker", role_name="lane", lane_key="lane", step_id=step_id)
    bus.step_pause(conn, sid, step_id, reason="hold")

    res = outer_loop.on_step_completed(None, conn, sid, step_id)
    assert res["action"] == "noop" and res["reason"] == "step_paused"

    bus.step_resume(conn, sid, step_id)
    bus.scope_pause(conn, sid, reason="scope hold")
    res2 = outer_loop.on_step_completed(None, conn, sid, step_id)
    assert res2["action"] == "noop" and res2["reason"] == "scope_paused"

    # A digest may not be claimed while a step is parked.
    bus.scope_resume(conn, sid)
    bus.step_pause(conn, sid, step_id, reason="hold again")
    assert bus.scope_claim_digest(conn, sid) is False


def test_topo07_hive_task_pause_and_resume_round_trip(tool_env):
    conn = tool_env["conn"]
    sid = "sw-topo07-tool"
    _open_scope(conn, sid, owner="w34_pri")
    bus.roster_upsert(conn, sid, "w34_coord", role_name="coordinator", role_profile="coordinator", parent_session="w34_pri")
    step_id = _step(conn, sid, "work")

    payload = json.loads(tools.hive_task({"action": "pause_step", "task": f"#{step_id}", "reason": "need migration"}, session_id="w34_coord"))
    assert payload["ok"] is True, payload
    assert payload["action"] == "pause_step" and payload["status"] == "paused"
    assert payload["from_status"] == "pending" and payload["changed"] is True
    assert payload["paused_step_ids"] == [step_id]
    assert "resume_step" in payload["next"]

    dag = json.loads(tools.hive_task({"action": "dag"}, session_id="w34_coord"))
    node = next(n for n in dag["nodes"] if n["step_id"] == step_id)
    assert node["status"] == "paused" and node["ready"] is False

    refused = json.loads(tools.hive_scope({"action": "close", "scope_id": sid, "summary": "done"}, session_id="w34_pri"))
    assert refused["ok"] is False and refused["error_code"] == "paused_steps", refused

    resumed = json.loads(tools.hive_task({"action": "resume_step", "task": f"#{step_id}"}, session_id="w34_coord"))
    assert resumed["ok"] is True and resumed["status"] == "pending" and resumed["resumed"] is True
    assert resumed["paused_step_ids"] == []


def test_topo07_scope_suspend_persists_and_resumes_its_open_lanes(tool_env):
    conn = tool_env["conn"]
    sid = "sw-topo07-suspend"
    _open_scope(conn, sid, owner="w34_pri")
    step_id = _step(conn, sid, "runner")

    suspended = json.loads(
        tools.hive_scope({"action": "suspend", "scope_id": sid, "reason": "overnight"}, session_id="w34_pri")
    )
    assert suspended["ok"] is True and suspended["suspended"] is True
    assert suspended["paused_step_ids"] == [step_id]
    assert _status(conn, sid, step_id) == "paused"
    assert bus.scope_is_paused(conn, sid) is True

    resumed = json.loads(tools.hive_scope({"action": "resume", "scope_id": sid}, session_id="w34_pri"))
    assert resumed["ok"] is True and resumed["suspended"] is False
    assert [r["step_id"] for r in resumed["resumed_steps"]] == [step_id]
    assert _status(conn, sid, step_id) == "pending"
    assert bus.scope_is_paused(conn, sid) is False


def test_topo07_pause_of_a_terminal_step_is_refused(env):
    conn = env["conn"]
    sid = "sw-topo07-e"
    _open_scope(conn, sid)
    step_id = _step(conn, sid, "done-lane")
    conn.execute("UPDATE steps SET status='done', ended_ts=? WHERE scope_id=? AND step_id=?", (time.time(), sid, step_id))
    conn.commit()
    res = bus.step_pause(conn, sid, step_id)
    assert res["ok"] is False and "terminal" in res["error"]
    # A terminal step cannot be parked — and pausing a missing one is a typed refusal too.
    assert bus.step_pause(conn, sid, 99999)["ok"] is False


# --------------------------------------------------------------------------- #
# TOPO-08 / FRIC-10 — the P3 three-turn pocket
# --------------------------------------------------------------------------- #
def _p3_scope(conn, sid: str, *, owner: str = "w34_pri") -> None:
    bus.scope_open(
        conn,
        root_swarm_id=sid,
        scope_id=sid,
        owner_session=owner,
        tier="C",
        vision_anchor={"goal": "fix the off-by-one"},
        loop_spec={"tier": "C", "profile": "P3"},
    )


def _builder_done(conn, sid: str, *, builder: str = "w34_worker", name: str = "builder") -> int:
    bus.roster_upsert(conn, sid, builder, role_name=name, role_profile="coder", parent_session="w34_pri")
    step_id = _step(conn, sid, name)
    bus.step_claim_cas(conn, sid, builder, role_name=name, lane_key=name, step_id=step_id)
    bus.artifact_add(conn, sid, builder, f"{name}.diff", type_value="delta", body="diff --git", step_id=step_id, attempt=1)
    bus.evidence_record(conn, sid, step_id, 1, builder, "pytest -q", 0, git_tree_sha="")
    bus.step_submit(conn, sid, step_id, builder, "done", summary=f"{name} fixed it", git_tree_sha="")
    return step_id


def test_topo08_p3_builder_submit_chains_a_verifier_on_its_tree(env, monkeypatch):
    conn = env["conn"]
    sid = "sw-topo08-a"
    _p3_scope(conn, sid)
    spawned: list[tuple[str, int]] = []
    monkeypatch.setattr(outer_loop, "spawn_step", lambda ctx, c, scope, step: spawned.append((scope, step)) or {"ok": True, "launched": True})

    builder_step = _builder_done(conn, sid)
    res = outer_loop.on_step_completed(None, conn, sid, builder_step)
    assert res["action"] == "p3_spawned_verifier", res
    assert res["pocket_profile"] == "P3" and res["turns_used"] == 2
    assert res["verified_step_id"] == builder_step
    verifier_step = int(res["verifier_step_id"])
    assert spawned == [(sid, verifier_step)]
    pkt = _packet(conn, sid, verifier_step)
    assert pkt["verify_of_step"] == builder_step
    assert pkt["verify_of_attempt"] == 1
    assert pkt["p3_autochain"] is True
    verifier_row = bus.step_get(conn, sid, verifier_step) or {}
    assert verifier_row["role_profile"] == "verifier"

    # A second completion of the same builder attempt does not create a duplicate verifier.
    res2 = outer_loop.on_step_completed(None, conn, sid, builder_step)
    assert res2.get("action") != "p3_spawned_verifier"
    assert len(spawned) == 1


def test_topo08_p3_verifier_pass_finalizes_a_verified_close(env, monkeypatch):
    conn = env["conn"]
    sid = "sw-topo08-b"
    _p3_scope(conn, sid)
    monkeypatch.setattr(outer_loop, "spawn_step", lambda *a, **k: {"ok": True, "launched": True})
    builder_step = _builder_done(conn, sid)
    chain = outer_loop.on_step_completed(None, conn, sid, builder_step)
    verifier_step = int(chain["verifier_step_id"])

    bus.roster_upsert(conn, sid, "w34_ver", role_name="qa", role_profile="verifier", parent_session="w34_pri")
    bus.step_claim_cas(conn, sid, "w34_ver", role_name="qa", lane_key=f"verify-builder-a1", step_id=verifier_step)
    verdict = bus.verdict_record(conn, sid, builder_step, 1, "w34_ver", "PASS", body="suite green")
    assert verdict.get("ok") is not False
    bus.step_submit(conn, sid, verifier_step, "w34_ver", "done", summary="PASS")

    closed = outer_loop.on_step_completed(None, conn, sid, verifier_step)
    assert closed["action"] == "p3_verified_close", closed
    assert closed["turns_used"] == 3
    scope = bus.scope_get(conn, sid) or {}
    assert scope["state"] == "closed"
    assert scope["closed_by"] == "verifier"


def test_topo08_non_pocket_scopes_now_use_python_baton_verifier(env, monkeypatch):
    conn = env["conn"]
    sid = "sw-topo08-c"
    _open_scope(conn, sid, tier="B")
    spawned: list[int] = []
    monkeypatch.setattr(outer_loop, "spawn_step", lambda ctx, c, scope, step: spawned.append(step) or {"ok": True})
    builder_step = _builder_done(conn, sid)
    res = outer_loop.on_step_completed(None, conn, sid, builder_step)
    # Wave 29.1: every B/C builder round dispatches a verifier via the Python baton
    # (no longer P3-only); the P3 pocket keeps its own p3_spawned_verifier payload.
    assert res.get("action") == "baton_spawned_verifier", res
    assert res.get("baton_engine") is True
    assert spawned == [int(res["verifier_step_id"])]


# --------------------------------------------------------------------------- #
# TOPO-10 — workflow templates
# --------------------------------------------------------------------------- #
def test_topo10_builtin_catalog_is_complete_and_normalized():
    catalog = {row["name"]: row for row in bus.workflow_catalog()}
    assert {
        "tdd",
        "bugfix-fast",
        "security-audit",
        "map-reduce",
        "race-best-of-3",
        "research-brief",
    }.issubset(set(catalog))
    for name in catalog:
        tpl = bus.workflow_template(name)
        assert tpl["name"] == name and tpl["steps"], name
        # every dependency points at an earlier step, so the DAG can only run forward
        for idx, step in enumerate(tpl["steps"]):
            for dep in step.get("depends_on_indices") or []:
                assert 0 <= dep < idx, (name, step["name"], dep)
    tdd = bus.workflow_template("tdd")
    assert [s["name"] for s in tdd["steps"]] == ["red", "green", "refactor", "verify"]
    assert tdd["steps"][3]["requires_verdict"] is True
    race = bus.workflow_template("race-best-of-3")
    assert {s.get("race_group") for s in race["steps"] if s.get("race_group")} == {"best-of-3"}
    assert bus.workflow_template("nope") is None


def test_topo10_workflow_subtasks_plan_a_runnable_dag(env):
    conn = env["conn"]
    sid = "sw-topo10-a"
    _open_scope(conn, sid)
    tpl = bus.workflow_template("bugfix-fast")
    subs = bus.workflow_subtasks(tpl, goal="login 500s", paths=["src/**"])
    assert [s["name"] for s in subs] == ["reproduce", "fix", "verify"]
    assert subs[1]["depends_on_indices"] == [0]
    assert subs[2]["requires_verdict"] is True
    # `breaker` is a judge role (it falsifies, it does not write), so only the coder inherits paths.
    assert "allowed_paths" not in subs[0]
    assert subs[1]["allowed_paths"] == ["src/**"]
    assert "login 500s" in subs[0]["objective"]

    plan = bus.plan_steps(conn, sid, subs, actor_session="w34_coord", kind="lane", wave_num=1)
    assert plan["ok"] is True, plan
    rows = [bus.step_get(conn, sid, int(i)) for i in plan["created_step_ids"]]
    assert [r["name"] for r in rows] == ["reproduce", "fix", "verify"]
    assert json.loads(rows[1]["depends_on_json"]) == [plan["created_step_ids"][0]]
    assert int(rows[2]["requires_verdict"]) == 1
    ready = [s["name"] for s in bus.step_ready(conn, sid)]
    assert ready == ["reproduce"]  # the DAG is sequenced, not flat


def test_topo10_repo_workflow_file_overrides_a_builtin(env, tmp_path):
    conn = env["conn"]
    repo = tmp_path / "wf-repo"
    (repo / ".swarm" / "workflows").mkdir(parents=True)
    (repo / ".swarm" / "workflows" / "tdd.yaml").write_text(
        "name: tdd\n"
        "title: House TDD\n"
        "steps:\n"
        "  - name: failing-test\n"
        "    role: coder\n"
        "    objective: write the failing test for {goal}\n"
        "  - name: fix\n"
        "    role: coder\n"
        "    depends_on: [failing-test]\n"
        "    objective: make it pass\n",
        encoding="utf-8",
    )
    tpl = bus.load_workflow("tdd", project_root=str(repo))
    assert tpl["title"] == "House TDD"
    assert [s["name"] for s in tpl["steps"]] == ["failing-test", "fix"]
    assert tpl["steps"][1]["depends_on_indices"] == [0]
    assert tpl["source"].endswith(".swarm/workflows/tdd.yaml")
    # Without a repo override the built-in of the same name is still what loads.
    assert bus.load_workflow("tdd")["source"] == "builtin"
    catalog = {row["name"]: row for row in bus.workflow_catalog(project_root=str(repo))}
    assert catalog["tdd"]["source"].endswith("tdd.yaml")


def test_topo10_broken_workflow_file_is_refused_not_guessed(tmp_path):
    repo = tmp_path / "broken"
    (repo / ".swarm" / "workflows").mkdir(parents=True)
    (repo / ".swarm" / "workflows" / "loop.yaml").write_text(
        "name: loop\nsteps:\n  - name: a\n    depends_on: [b]\n  - name: b\n",
        encoding="utf-8",
    )
    assert bus.load_workflow("loop", project_root=str(repo)) is None


def test_topo10_launch_plans_the_workflow_and_refuses_unknown_names(tool_env):
    conn = tool_env["conn"]
    ok = json.loads(
        tools.hive_scope(
            {"action": "launch", "goal": "Fix the 500 on login", "workflow": "bugfix-fast", "profile": "P3", "wait": False},
            session_id="w34_pri",
        )
    )
    assert ok["ok"] is True, ok
    assert ok["workflow"]["name"] == "bugfix-fast"
    assert ok["workflow"]["source"] == "builtin"
    assert ok["workflow"]["steps"] == ["reproduce", "fix", "verify"]
    assert ok["plan"]["planned"] is True and len(ok["plan"]["created_step_ids"]) == 3
    scope_id = ok["scope_id"]
    spec = json.loads((bus.scope_get(conn, scope_id) or {}).get("loop_spec_json") or "{}")
    assert spec["workflow"] == "bugfix-fast"

    bad = json.loads(tools.hive_scope({"action": "launch", "goal": "x", "workflow": "no-such-flow", "wait": False}, session_id="w34_pri"))
    assert bad["ok"] is False and bad["error_code"] == "unknown_workflow"
    assert "tdd" in bad["known_workflows"] and "bugfix-fast" in bad["known_workflows"]


def test_topo10_a_workflow_declared_at_open_is_what_the_launch_plans(tool_env):
    """`hive_scope(action='open', workflow=…)` must not be decorative.

    The open path records the template on the scope's ``loop_spec_json`` and promises a later
    launch plans from it; a launch that only read its own argument would silently fall back to the
    generic preset fan-out. The declared template wins unless the launch names another one.
    """
    conn = tool_env["conn"]
    opened = json.loads(
        tools.hive_scope(
            {"action": "open", "goal": "Add a settings page with tests", "workflow": "tdd"},
            session_id="w34_pri",
        )
    )
    assert opened["ok"] is True, opened
    scope_id = opened["scope_id"]

    launched = json.loads(tools.hive_scope({"action": "launch", "goal": "Add a settings page with tests", "wait": False}, session_id="w34_pri"))
    assert launched["ok"] is True, launched
    assert launched["workflow"]["name"] == "tdd"
    assert launched["workflow"]["steps"][:1] == ["red"]
    steps = [str(s.get("name") or "") for s in (bus.step_list(conn, scope_id) or [])]
    assert "red" in steps and "green" in steps

    # An explicit launch argument still wins over the recorded shape.
    other = json.loads(tools.hive_scope({"action": "open", "goal": "Ship a fix", "workflow": "tdd"}, session_id="w34_coord"))
    assert other["ok"] is True, other
    overridden = json.loads(
        tools.hive_scope({"action": "launch", "goal": "Ship a fix", "workflow": "bugfix-fast", "wait": False}, session_id="w34_coord")
    )
    assert overridden["ok"] is True and overridden["workflow"]["name"] == "bugfix-fast"


# --------------------------------------------------------------------------- #
# PROJ-02 — unborn HEAD
# --------------------------------------------------------------------------- #
def test_proj02_unborn_head_gets_a_shared_baseline_and_shadow_repo(env, tmp_path):
    conn = env["conn"]
    sid = "sw-proj02"
    _open_scope(conn, sid)
    repo = _gitkit.empty_repo(tmp_path / "fresh")
    (repo / "app.py").write_text("print('hi')\n", encoding="utf-8")
    bus_root = tmp_path / "bus"
    bus_root.mkdir()

    assert _gitkit.git(repo, "rev-parse", "--verify", "HEAD").returncode != 0

    first = worktrees_git.provision_worker_worktree(repo, bus_root, sid, "lane-a")
    assert first["ok"] is True and first["mode"] == "worktree", first
    assert first["unborn_head"] is True
    assert first["unborn_baseline_commit"] == first["base_sha"]
    # The repo is still unborn: the baseline is a base object, not a commit on the user's branch.
    assert _gitkit.git(repo, "rev-parse", "--verify", "HEAD").returncode != 0
    assert _gitkit.git(repo, "cat-file", "-e", f"{first['base_sha']}^{{commit}}").returncode == 0
    # The lane really has the tree, and it can commit on it.
    wt = Path(first["worktree_path"])
    assert (wt / "app.py").read_text(encoding="utf-8") == "print('hi')\n"
    (wt / "app.py").write_text("print('bye')\n", encoding="utf-8")
    assert _gitkit.git(wt, "commit", "-am", "change").returncode == 0

    # Every later lane shares the same root commit, so the branches stay mergeable.
    second = worktrees_git.provision_worker_worktree(repo, bus_root, sid, "lane-b")
    assert second["base_sha"] == first["base_sha"]

    shadow = first.get("shadow_git") or {}
    assert shadow.get("ok") is True, first
    shadow_dir = Path(shadow["git_dir"])
    assert (shadow_dir / "HEAD").is_file()
    assert shadow.get("head")
    registry = json.loads((bus_root / "shadow-git" / "registry.json").read_text(encoding="utf-8"))
    assert any(str(v.get("git_dir")) == str(shadow_dir) for v in registry.values())
    assert second.get("shadow_git", {}).get("git_dir") == str(shadow_dir)


# --------------------------------------------------------------------------- #
# PROJ-07 — pre-dirty trees
# --------------------------------------------------------------------------- #
def test_proj07_pre_dirty_edits_ride_along_under_a_human_baseline(env, tmp_path):
    conn = env["conn"]
    sid = "sw-proj07"
    _open_scope(conn, sid)
    repo = tmp_path / "dirty"
    base = _gitkit.init_repo(repo, files={"src/app.py": "VALUE = 1\n", "src/other.py": "OTHER = 0\n"})
    (repo / "src" / "app.py").write_text("VALUE = 42\n", encoding="utf-8")  # uncommitted human edit
    (repo / "src" / "secret.env").write_text("TOKEN=1\n", encoding="utf-8")  # untracked: not copied
    bus_root = tmp_path / "bus"
    bus_root.mkdir()

    res = worktrees_git.provision_worker_worktree(repo, bus_root, sid, "lane-a", base)
    assert res["ok"] is True, res
    pre = res["pre_dirty"]
    assert pre["files"] == ["src/app.py"]
    assert pre["label"] == "human:external"
    assert pre["baseline_commit"]
    assert res["base_sha"] == base

    wt = Path(res["worktree_path"])
    # The worker sees exactly what the human sees.
    assert (wt / "src" / "app.py").read_text(encoding="utf-8") == "VALUE = 42\n"
    assert not (wt / "src" / "secret.env").exists()
    # ...as *uncommitted* work: the lane branch still starts at the real base.
    assert _gitkit.git(wt, "rev-parse", "HEAD").stdout.strip() == base
    assert "src/app.py" in _gitkit.git(wt, "status", "--porcelain").stdout

    # The baseline is an explicit, attributable record that moves no branch.
    assert pre["ref"] == "refs/human/external/sw-proj07"
    assert _gitkit.git(repo, "rev-parse", pre["ref"]).stdout.strip() == pre["baseline_commit"]
    subject = _gitkit.git(repo, "log", "-1", "--format=%s", pre["baseline_commit"]).stdout.strip()
    assert subject.startswith("human:external baseline")

    # A lane that adds its own file commits only its own work; the human's untouched edit is not
    # folded into the lane commit (and so cannot collide with their live working tree later).
    (wt / "src" / "feature.py").write_text("FEATURE = 1\n", encoding="utf-8")
    ok, info, committed = worktrees_git._stage_and_commit_worktree(str(wt), "test: lane work")
    assert ok is True and committed is True, info
    files = _gitkit.git(wt, "show", "--name-only", "--pretty=format:", "HEAD").stdout
    assert "src/feature.py" in files
    assert "src/app.py" not in files


def test_proj07_clean_tree_records_no_baseline(env, tmp_path):
    sid = "sw-proj07-clean"
    _open_scope(env["conn"], sid)
    repo = tmp_path / "clean"
    base = _gitkit.init_repo(repo, files={"src/app.py": "VALUE = 1\n"})
    bus_root = tmp_path / "bus"
    bus_root.mkdir()
    res = worktrees_git.provision_worker_worktree(repo, bus_root, sid, "lane-a", base)
    assert res["ok"] is True
    assert "pre_dirty" not in res
    assert _gitkit.git(repo, "rev-parse", "--verify", "refs/human/external/sw-proj07-clean").returncode != 0


# --------------------------------------------------------------------------- #
# PROJ-09 — nested sub-repositories
# --------------------------------------------------------------------------- #
def _umbrella(tmp_path: Path) -> Path:
    umbrella = tmp_path / "acme-app"
    umbrella.mkdir()
    _gitkit.init_repo(umbrella / "frontend", files={"src/ui.ts": "export const x = 1;\n"})
    _gitkit.init_repo(umbrella / "backend", files={"app/main.py": "print('x')\n"})
    return umbrella


def test_proj09_nested_repos_are_detected_and_resolved(tmp_path):
    umbrella = _umbrella(tmp_path)
    roots = guard_paths.detect_nested_repo_roots(str(umbrella))
    assert sorted(r["rel"] for r in roots) == ["backend", "frontend"]

    picked = guard_paths.umbrella_repo_target(str(umbrella), ["frontend/src/ui.ts"])
    assert picked["mode"] == "nested"
    assert Path(picked["repo"]).name == "frontend"
    assert len(picked["repos"]) == 2

    ambiguous = guard_paths.umbrella_repo_target(str(umbrella))
    assert ambiguous["mode"] == "ambiguous" and ambiguous["repo"] == ""

    split = guard_paths.umbrella_repo_target(str(umbrella), ["frontend/src/ui.ts", "backend/app/main.py"])
    assert split["mode"] == "ambiguous"
    assert "split the lane" in split["reason"]

    assert guard_paths.detect_nested_repo_roots(str(tmp_path / "nope")) == []


def test_proj09_umbrella_lane_provisions_from_its_own_subrepo(tmp_path):
    umbrella = _umbrella(tmp_path)
    bus_root = tmp_path / "bus"
    bus_root.mkdir()
    res = worktrees_git.provision_worker_worktree(umbrella, bus_root, "sw-proj09", "ui", lane_paths=["frontend/src/ui.ts"])
    assert res["ok"] is True, res
    assert Path(res["provisioning_repo"]).name == "frontend"
    assert sorted(Path(r["path"]).name for r in res["nested_repos"]) == ["backend", "frontend"]
    wt = Path(res["worktree_path"])
    assert (wt / "src" / "ui.ts").is_file()
    assert _gitkit.git(umbrella / "frontend", "branch", "--list", "swarm/sw-proj09/ui").stdout.strip()

    # Without a path to disambiguate, provisioning refuses instead of guessing a project.
    refused = worktrees_git.provision_worker_worktree(umbrella, bus_root, "sw-proj09", "either")
    assert refused["ok"] is False
    assert refused["fallback"] == "shared_claims"
    assert "several nested repositories" in refused["reason"]
    assert len(refused["nested_repos"]) == 2


# --------------------------------------------------------------------------- #
# PROJ-10 — polyglot hydration and .worktreeinclude
# --------------------------------------------------------------------------- #
@pytest.mark.skipif(os.name != "nt", reason="junction hydration is the Windows path; POSIX uses symlinks")
def test_proj10_hydration_links_vendor_cargo_and_gradle_caches(env, tmp_path, monkeypatch):
    sid = "sw-proj10"
    _open_scope(env["conn"], sid)
    repo = tmp_path / "polyglot"
    base = _gitkit.init_repo(repo, files={"src/app.py": "VALUE = 1\n"})
    for dep in ("node_modules", "vendor", ".gradle", ".cargo", "target"):
        (repo / dep).mkdir()
        (repo / dep / "marker.txt").write_text(dep, encoding="utf-8")
    shared_cargo = tmp_path / "shared-cargo"
    shared_cargo.mkdir()
    monkeypatch.setenv("CARGO_TARGET_DIR", str(shared_cargo))
    bus_root = tmp_path / "bus"
    bus_root.mkdir()

    res = worktrees_git.provision_worker_worktree(repo, bus_root, sid, "lane-a", base)
    assert res["ok"] is True, res
    hydration = res["hydration"]
    assert hydration["shared"]["cargo_target_dir"] == str(shared_cargo)
    assert set(hydration["linked"]) <= {"node_modules", "vendor", ".gradle", ".cargo"}
    assert "node_modules" in hydration["linked"]
    wt = Path(res["worktree_path"])
    assert (wt / "vendor" / "marker.txt").is_file()
    # A shared CARGO_TARGET_DIR already covers cargo, so no second (divergent) target junction.
    assert (wt / "target").is_dir() is False


@pytest.mark.skipif(os.name != "nt", reason="read-only attribute check is Windows-specific")
def test_proj10_worktreeinclude_copies_test_env_readonly_and_refuses_secrets(env, tmp_path):
    sid = "sw-proj10-inc"
    _open_scope(env["conn"], sid)
    repo = tmp_path / "inc"
    base = _gitkit.init_repo(repo, files={"src/app.py": "VALUE = 1\n"}, gitignore=".env*\ndist/\n")
    # Untracked, git-ignored local test env: only `.worktreeinclude` can bring these in.
    (repo / "config").mkdir(exist_ok=True)
    (repo / ".env.test").write_text("DB=test\n", encoding="utf-8")
    (repo / "config" / ".env.local").write_text("API=local\n", encoding="utf-8")
    (repo / ".env.production").write_text("SECRET=prod\n", encoding="utf-8")
    (repo / ".worktreeinclude").write_text(
        ".env.test\nconfig/.env.local\n.env.production\n", encoding="utf-8"
    )
    bus_root = tmp_path / "bus"
    bus_root.mkdir()

    res = worktrees_git.provision_worker_worktree(repo, bus_root, sid, "lane-a", base)
    assert res["ok"] is True, res
    inc = res["worktreeinclude"]
    assert sorted(inc["copied"]) == [".env.test", "config/.env.local"]
    assert sorted(inc["protected_test_env"]) == [".env.test", "config/.env.local"]
    assert ".env.production" in inc["refused"]
    wt = Path(res["worktree_path"])
    env_file = wt / ".env.test"
    assert env_file.read_text(encoding="utf-8") == "DB=test\n"
    assert not (env_file.stat().st_mode & stat.S_IWRITE)
    assert not (wt / ".env.production").exists()

    # Even listed, a test-env file is never staged or committed by the lane.
    assert worktrees_git._stage_and_commit_worktree(str(wt), "test: stage lane")[0] is True
    tracked = _gitkit.git(wt, "ls-files").stdout
    assert ".env.test" not in tracked and ".env.local" not in tracked


def test_proj10_nested_repo_files_are_not_swallowed_by_the_parent_commit(tmp_path):
    repo = tmp_path / "parent"
    base = _gitkit.init_repo(repo, files={"src/app.py": "VALUE = 1\n"}, gitignore="dist/\n")
    _gitkit.init_repo(repo / "frontend", files={"src/ui.ts": "export const x = 1;\n"})
    bus_root = tmp_path / "bus"
    bus_root.mkdir()
    res = worktrees_git.provision_worker_worktree(repo, bus_root, "sw-proj10-nested", "lane-a", base)
    assert res["ok"] is True, res
    wt = Path(res["worktree_path"])
    # Simulate a lane that dropped a nested repo into its worktree.
    (wt / "frontend").mkdir(parents=True, exist_ok=True)
    (wt / "frontend" / "src").mkdir(parents=True, exist_ok=True)
    (wt / "frontend" / "src" / "ui.ts").write_text("export const x = 2;\n", encoding="utf-8")
    _gitkit.git(wt / "frontend", "init", "-q")
    (wt / "src" / "app.py").write_text("VALUE = 3\n", encoding="utf-8")

    ok, info, committed = worktrees_git._stage_and_commit_worktree(str(wt), "test: subrepo safe")
    assert ok is True and committed is True, info
    files = _gitkit.git(wt, "show", "--name-only", "--pretty=format:", "HEAD").stdout
    assert "src/app.py" in files
    assert "frontend/src/ui.ts" not in files


# --------------------------------------------------------------------------- #
# TOPO-07 precedence & Wave 3.4 close-out integration
# --------------------------------------------------------------------------- #
def test_topo07_scope_pause_outranks_a_step_pause_for_every_lane(env, monkeypatch):
    """A suspended scope answers first, even when the lane itself is also parked.

    The runner used to leak ``step_paused`` for a scope the operator had suspended (both levels
    were parked, and the step check could answer first). Scope level is the precedence rule: an
    operator's hold outranks a lane's own park, for every step of the scope.
    """
    conn = env["conn"]
    sid = "sw-topo07-prec"
    _open_scope(conn, sid)
    parked = _step(conn, sid, "lane-parked")
    open_lane = _step(conn, sid, "lane-open")
    bus.step_pause(conn, sid, parked, reason="operator sequencing")

    paused = bus.scope_pause(conn, sid, reason="nightly freeze")
    assert paused["ok"] is True and paused["paused_step_ids"] == [open_lane]
    # Both levels are parked at once: the exact state that produced the ambiguity.
    assert bus.scope_is_paused(conn, sid) is True
    assert bus.step_is_paused(bus.step_get(conn, sid, parked)) is True
    assert bus.step_is_paused(bus.step_get(conn, sid, open_lane)) is True

    for step_id in (parked, open_lane):
        res = outer_loop.on_step_completed(None, conn, sid, step_id)
        assert res["action"] == "noop" and res["reason"] == "scope_paused", res
        assert res["step_id"] == step_id

    # Determinism: the answer comes from the scope row the runner already holds, so it cannot
    # flip to ``step_paused`` when a bus facade lookup disagrees or is unavailable.
    monkeypatch.setattr(outer_loop._bus, "scope_is_paused", lambda *_a, **_k: False, raising=False)
    for step_id in (parked, open_lane):
        assert outer_loop.on_step_completed(None, conn, sid, step_id)["reason"] == "scope_paused"

    # Resume releases the scope and only the scope-wide park; the operator's own park survives,
    # and only then does the runner report the step-level reason.
    resumed = bus.scope_resume(conn, sid, reason="thaw")
    assert resumed["resumed_steps"] == [{"step_id": open_lane, "status": "pending"}]
    assert bus.scope_is_paused(conn, sid) is False
    assert bus.step_is_paused(bus.step_get(conn, sid, parked)) is True
    assert outer_loop.on_step_completed(None, conn, sid, parked)["reason"] == "step_paused"


def test_topo07_pause_without_a_spec_write_still_reads_as_a_scope_pause(env):
    """``mark_spec=False`` (the ``hive_scope(action='suspend')`` path) can never under-report.

    A caller that already persisted its own ``loop_spec_json`` asks the bus to skip the spec
    write. The suspension flag itself must still be recorded, otherwise steps end up parked under
    a scope that reads as live — which is how the runner answered ``step_paused`` for a paused
    scope.
    """
    conn = env["conn"]
    sid = "sw-topo07-markspec"
    _open_scope(conn, sid)
    step_id = _step(conn, sid, "lane")

    res = bus.scope_pause(conn, sid, reason="caller-owned spec", mark_spec=False)
    assert res["ok"] is True and res["paused_step_ids"] == [step_id]
    assert bus.scope_is_paused(conn, sid) is True
    assert _status(conn, sid, step_id) == "paused"
    assert outer_loop.on_step_completed(None, conn, sid, step_id)["reason"] == "scope_paused"

    out = bus.scope_resume(conn, sid, mark_spec=False)
    assert out["ok"] is True and out["resumed_steps"] == [{"step_id": step_id, "status": "pending"}]
    assert bus.scope_is_paused(conn, sid) is False


def test_topo07_hooks_read_the_scope_row_not_a_stale_in_process_map(env):
    """The persisted pause is the single source of truth for the prompt hooks too.

    A process that learned about a pause in memory must not keep a scope "suspended" after the
    resume landed in SQLite; otherwise the hooks and the runner disagree about the same scope.
    """
    conn = env["conn"]
    sid = "sw-topo07-hooks"
    _open_scope(conn, sid)
    bus.scope_pause(conn, sid, reason="hold")
    assert session_maps.is_scope_suspended(bus.scope_get(conn, sid)) is True
    # Simulate a long-lived process that also cached the pause in its in-process map.
    session_maps.set_scope_suspended(sid, True)
    bus.scope_resume(conn, sid, reason="thaw")
    try:
        assert session_maps.is_scope_suspended(bus.scope_get(conn, sid)) is False
    finally:
        session_maps.set_scope_suspended(sid, False)


def test_topo07_a_suspended_scope_is_never_closed_by_a_late_verdict(env):
    """The close gate honours a pause too: a PASS that landed before the hold cannot close it."""
    conn = env["conn"]
    sid = "sw-topo07-gate"
    _open_scope(conn, sid, tier="C")
    step_id = _step(conn, sid, "build")
    conn.execute(
        "UPDATE steps SET status = 'done' WHERE scope_id = ? AND step_id = ?", (sid, step_id)
    )
    conn.commit()
    # A pocket scope with nothing parked would close; suspend it and the gate must refuse.
    bus.scope_pause(conn, sid, reason="hold before close")
    scope = bus.scope_get(conn, sid)
    assert outer_loop._p3_finalize_verified_close(None, conn, scope, verified_step_id=step_id) is None
    assert (bus.scope_get(conn, sid) or {}).get("state") == "open"

    bus.scope_resume(conn, sid, reason="thaw")
    scope = bus.scope_get(conn, sid)
    assert outer_loop._p3_finalize_verified_close(None, conn, scope, verified_step_id=step_id) is not None


def test_topo07_watchdog_does_not_revive_lanes_of_a_suspended_scope(env):
    conn = env["conn"]
    sid = "sw-topo07-wd"
    _open_scope(conn, sid)
    step_id = _step(conn, sid, "orphan")
    bus.scope_pause(conn, sid, reason="hold")
    # Force the very state the watchdog revives (a waiting lane with a dead assignee).
    conn.execute(
        "UPDATE steps SET status = 'waiting', child_session = 'dead_lane', started_ts = ? "
        "WHERE scope_id = ? AND step_id = ?",
        (time.time() - 3600, sid, step_id),
    )
    conn.commit()
    assert discovery.revive_stranded_waiting(conn, now_ts=time.time(), grace_s=1) == []
    assert _status(conn, sid, step_id) == "waiting"

    # Resuming re-arms the watchdog: the same lane is stranded again and is revived.
    bus.scope_resume(conn, sid, reason="thaw")
    conn.execute(
        "UPDATE steps SET status = 'waiting', child_session = 'dead_lane', started_ts = ? "
        "WHERE scope_id = ? AND step_id = ?",
        (time.time() - 3600, sid, step_id),
    )
    conn.commit()
    revived = discovery.revive_stranded_waiting(conn, now_ts=time.time(), grace_s=1)
    assert [r["step_id"] for r in revived] == [step_id]


def test_proj_provisioning_facts_reach_the_work_packet(env, tmp_path):
    """PROJ-07/09/10: pre_dirty, nested_repos and hydration are rendered when recorded."""
    conn = env["conn"]
    sid = "sw-proj-pkt"
    root = tmp_path / "umbrella"
    root.mkdir()
    _open_scope(conn, sid)
    packet = {
        "objective": "wire the lane",
        "project_root": str(root),
        "worktree_path": str(tmp_path / "wt" / "lane"),
        "allowed_paths": ["src/app.py"],
        "pre_dirty": {
            "files": ["src/app.py", "README.md"],
            "count": 2,
            "label": "human:external",
            "baseline_commit": "abcdef1234567890",
            "ref": "refs/human/external/sw-proj-pkt",
        },
        "nested_repos": [
            {"path": str(root / "frontend"), "rel": "frontend"},
            {"path": str(root / "backend"), "rel": "backend"},
        ],
        "provisioning_repo": str(root / "frontend"),
        "hydration": {"linked": ["node_modules", "vendor"], "shared": {"cargo_target_dir": str(tmp_path / "target")}},
        "worktreeinclude": {"copied": ["config/settings.test.json"], "protected_test_env": ["config/settings.test.json"], "refused": ["secrets/prod.json"]},
    }
    step_id = _step(conn, sid, "lane", work_packet=packet)
    text = loop_driver.compile_work_packet(conn, sid, step_id)
    assert "Human edits already present: 2" in text, text
    assert "src/app.py" in text and "abcdef12" in text
    assert "human:external" in text
    assert "Umbrella folder: it holds 2 nested repositories (frontend, backend)" in text, text
    assert "provisioned from `frontend`" in text
    assert "node_modules" in text and "cargo_target_dir=target" in text
    assert ".worktreeinclude" in text and "config/settings.test.json" in text
    # Absolute spellings of the project root never leak into the lane's brief.
    assert str(root) not in text


def test_wave34_new_surface_is_discoverable_in_the_tool_schemas():
    """TOPO-07/TOPO-10 surface is declared, and no earlier action was dropped to fit it."""
    schemas_mod = load("schemas")
    task_actions = set(schemas_mod.HIVE_TASK["parameters"]["properties"]["action"]["enum"])
    assert {"pause_step", "resume_step"} <= task_actions
    assert {
        "dag", "claim", "split", "plan_steps", "cancel", "reparent", "skip", "requeue",
        "lease", "checkpoint", "adopt_winner",
    } <= task_actions
    # v31 Cut 2: ``workflow`` is no longer LLM-facing on hive_scope (the handler still parses it).
    assert "workflow" not in schemas_mod.HIVE_SCOPE["parameters"]["properties"]
    assert '"workflow"' in (Path(__file__).resolve().parent.parent / "_tools" / "scope.py").read_text(encoding="utf-8")
    assert "workflow" not in schemas_mod.HIVE_TASK["parameters"]["properties"]
