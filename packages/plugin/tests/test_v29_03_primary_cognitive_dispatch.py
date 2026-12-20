"""Wave 29.3 — Primary-led cognitive topology dispatch, verbatim pinning & mid-flight promotion.

Proves:
  (a) ``/swarm <goal>`` computes a fast (<20 ms), zero-LLM Workspace Fact Snapshot and hands
      ``<goal>`` + ``<workspace_facts>`` to Primary instead of Python guessing a profile and
      spawning ``@coordinator``; explicit ``--workflow`` keeps its deterministic fused path;
  (b) Primary's ``hive_scope(launch, needs_coordinator=False, pin_sources=[...], steps=[...])``
      runs Builder -> Obligation Verifier -> verified Close via the Python baton with ZERO
      ``@coordinator`` spawns and mounts the pinned spec verbatim in Radix Stratum 1;
  (c) ``needs_coordinator=True`` spawns ``@coordinator`` for multi-workstream work;
  (d) a structural ``blocker`` inside a needs_coordinator=False run promotes/replans mid-flight
      by spawning ``@coordinator`` with ``NOTES.md`` + blocker state.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from _kit import load

bus = load("bus")
tools = load("tools")
init = load("__init__")
commands = load("commands")
loop_driver = load("loop_driver")
outer_loop = load("_runner.outer_loop")
shared_context = load("_runner.shared_context")
work_packet = load("_runner.work_packet")
worktree_handback = load("_runner.worktrees_handback")
radix = load("_runner.packets.radix")
probe_mod = load("_protocols.workspace_probe")
primary_packet = load("_runner.packets.primary")

PRIMARY = "primary"
COORD = "coordinator"


class _FakeCtx:
    def __init__(self, cwd: str = "") -> None:
        self._cwd = cwd
        self.tools: list[dict] = []
        self.hooks: dict[str, object] = {}
        self.commands: dict[str, dict] = {}
        self.skills: dict[str, object] = {}
        self.prompt_sections: dict[str, object] = {}
        self.injected: list[tuple[str, str]] = []
        self.dispatched: list[tuple[str, dict]] = []
        self.config: dict[str, object] = {"chore_sweep": False, "claims_enforce": "refuse"}
        self._seq = 0

    def get_config(self, key: str, default=None):
        return self.config.get(key, default)

    def session_cwd(self) -> str:
        return self._cwd

    def register_tool(self, *, name, toolset, schema, handler):
        self.tools.append({"name": name, "toolset": toolset, "schema": schema, "handler": handler})

    def register_hook(self, name, fn):
        self.hooks[name] = fn

    def register_command(self, name, fn, **kwargs):
        self.commands[name] = {"fn": fn, **kwargs}

    def register_skill(self, name, path):
        self.skills[name] = name and path

    def register_system_prompt_section(self, name, fn, **kwargs):
        self.prompt_sections[name] = fn

    def register_delegation_provider(self, provider):
        pass

    def on_unload(self, fn):
        pass

    def inject_message(self, content, *, session_key="", **_kw):
        self.injected.append((session_key, content))
        return True

    def dispatch_tool(self, name, args=None, *, session_id="", **_kw):
        payload = dict(args or {})
        self.dispatched.append((name, payload))
        self._seq += 1
        if name == "delegate_task":
            return json.dumps({"ok": True, "subagent_id": f"sa-{self._seq}"})
        if name in tools.TOOL_HANDLERS:
            return tools.TOOL_HANDLERS[name](payload, session_id=session_id)
        return json.dumps({"ok": True, "subagent_id": f"sa-{self._seq}"})


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("HERMES_SWARM_DATA_DIR", str(tmp_path / "home" / "plugin-data"))
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    project = tmp_path / "project"
    project.mkdir(parents=True, exist_ok=True)
    try:
        loop_driver.reset_runtime_for_start()
    except Exception:
        pass
    ctx = _FakeCtx(cwd=str(project))
    init.register(ctx)
    tools.set_ctx(ctx)
    init._PLUGIN_CTX = ctx
    init.mark_swarm_opt_in(PRIMARY, slash_or_skill=True, user_armed=True)
    conn = bus.connect(db, pooled=False)
    yield SimpleNamespace(home=tmp_path / "home", db=db, conn=conn, ctx=ctx, project=project, tmp=tmp_path)
    try:
        loop_driver.shutdown_runtime()
    except Exception:
        pass
    try:
        tools.set_ctx(None)
    except Exception:
        pass
    init._PLUGIN_CTX = None
    try:
        bus.close_pooled(db)
    except Exception:
        pass
    shared_context.clear_cache()


def _tool(handler, args: dict, sid: str = PRIMARY) -> dict:
    out = handler(dict(args), session_id=sid)
    assert isinstance(out, str), out
    return json.loads(out)


def _write_project_yaml(project: Path, text: str) -> None:
    d = project / ".swarm"
    d.mkdir(parents=True, exist_ok=True)
    (d / "project.yaml").write_text(text, encoding="utf-8")


# --------------------------------------------------------------------------- #
# 1. Fast Workspace Fact Snapshot + Primary /swarm dispatch
# --------------------------------------------------------------------------- #


def test_workspace_probe_under_20ms_facts_candidates_and_project_pins(tmp_path):
    proj = tmp_path / "proj"
    (proj / "src" / "pkg").mkdir(parents=True)
    (proj / "docs").mkdir()
    (proj / "tests").mkdir()
    (proj / "src" / "pkg" / "app.py").write_text("def run():\n    return 1\n", encoding="utf-8")
    spec_text = "# LedgerLoop SPEC\n- S1: exact clause\n"
    (proj / "LEDGERLOOP-SPEC.md").write_text(spec_text, encoding="utf-8")
    (proj / "schema.sql").write_text("CREATE TABLE t(id INTEGER PRIMARY KEY);\n", encoding="utf-8")
    (proj / "README.md").write_text("# Demo\n", encoding="utf-8")
    _write_project_yaml(
        proj,
        "needs_coordinator: false\norchestration_mode: parallel\npin_sources:\n  - LEDGERLOOP-SPEC.md\n",
    )
    # Fast .git metadata (branch + dirty heuristic, no git subprocess).
    git = proj / ".git"
    git.mkdir()
    (git / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    idx = git / "index"
    idx.write_text("", encoding="utf-8")
    old = time.time() - 100
    os.utime(idx, (old, old))
    app = proj / "src" / "pkg" / "app.py"
    os.utime(app, None)

    snap = probe_mod.probe_workspace(str(proj), "build the LedgerLoop feature")
    assert snap["ok"] is True
    assert snap["elapsed_ms"] < 20.0 and snap["within_budget"] is True
    assert snap["file_count"] >= 4 and snap["dir_count"] >= 3
    assert {"src", "docs", "tests"} <= set(snap["top_level_subpackages"])
    cands = {c["path"]: c for c in snap["candidates"]}
    assert cands["LEDGERLOOP-SPEC.md"]["kind"] == "spec"
    assert cands["LEDGERLOOP-SPEC.md"]["bytes"] == (proj / "LEDGERLOOP-SPEC.md").stat().st_size
    assert cands["schema.sql"]["kind"] == "schema"
    assert snap["git"]["present"] is True and snap["git"]["branch"] == "main"
    assert snap["git"]["dirty"] is True
    assert snap["pinned_prefs"]["needs_coordinator"] is False
    assert snap["pinned_prefs"]["orchestration_mode"] == "parallel"
    assert snap["pin_sources"] == ["LEDGERLOOP-SPEC.md"]
    rendered = probe_mod.render_workspace_facts(snap)
    assert "<workspace_facts>" in rendered and "LEDGERLOOP-SPEC.md" in rendered
    assert "pinned prefs:" in rendered


def test_swarm_command_hands_goal_and_facts_to_primary_no_coordinator_spawn(env):
    proj = env.project
    (proj / "src").mkdir(exist_ok=True)
    (proj / "src" / "app.py").write_text("print('hi')\n", encoding="utf-8")
    (proj / "SPEC.md").write_text("# Spec\n- must be exact\n", encoding="utf-8")
    _write_project_yaml(proj, "needs_coordinator: false\npin_sources: [SPEC.md]\n")
    # Round-trip through the real registered /swarm command.
    cmd = env.ctx.commands["swarm"]["fn"]
    out = cmd("add a settings page --mode parallel", session_key="sess-v29-03", session_id="sess-v29-03")
    assert "launch queued" in out.lower() and "Primary" in out, out
    # Python did NOT call hive_scope/hive_spawn/delegate_task before Primary reasoned.
    assert env.ctx.dispatched == [], env.ctx.dispatched
    scopes = env.conn.execute("SELECT COUNT(*) FROM scopes").fetchone()[0]
    assert scopes == 0
    assert env.ctx.injected, "Primary turn was not delivered"
    content = env.ctx.injected[-1][1]
    assert "add a settings page" in content
    assert "<workspace_facts>" in content and "</workspace_facts>" in content
    assert "SPEC.md" in content and "pinned prefs:" in content
    assert "needs_coordinator" in content and "hive_scope(action='launch'" in content
    assert '"topology": "parallel"' in content
    assert "cli:--mode" in content


def test_swarm_explicit_workflow_keeps_deterministic_fused_path(env):
    proj = env.project
    wf_dir = proj / ".swarm" / "workflows"
    wf_dir.mkdir(parents=True)
    wf_text = (
        "name: flow\ntitle: Flow\ntopology: sequential\nsteps:\n"
        "  - name: build\n    role: coder\n    objective: Build it\n"
    )
    (wf_dir / "flow.yaml").write_text(wf_text, encoding="utf-8")
    handler = commands._make_swarm_launch_handler(env.ctx)
    out = handler("--workflow flow.yaml build the page", session_id="sess-wf")
    assert "launch queued" in out.lower(), out
    assert env.ctx.dispatched and env.ctx.dispatched[0][0] == "hive_scope"
    args = env.ctx.dispatched[0][1]
    assert args["action"] == "launch" and args["workflow"] == "flow.yaml"
    # An explicit path (not only a .swarm/workflows/<name>.yaml slug) loads deterministically.
    tpl = bus.load_workflow(str(wf_dir / "flow.yaml"), project_root=str(proj))
    assert tpl is not None and [s["name"] for s in tpl["steps"]] == ["build"]


def test_shared_context_auto_detects_referenced_spec_within_budget(tmp_path):
    proj = tmp_path / "ctx-pin"
    proj.mkdir()
    spec = "# REF-SPEC\n- clause alpha must be exact\n"
    (proj / "REF-SPEC.md").write_text(spec, encoding="utf-8")
    (proj / "src").mkdir()
    (proj / "src" / "app.py").write_text("def run():\n    return 1\n", encoding="utf-8")
    pack = shared_context.build_shared_context_pack(
        "scope-pin-auto", str(proj), ["src/app.py"], budget_chars=4000, use_cache=False,
        goal="Implement the service per REF-SPEC.md",
    )
    assert pack["pinned_sources"] and pack["pinned_sources"][0]["path"] == "REF-SPEC.md"
    assert pack["pinned_sources"][0]["origin"] == "auto_detected"
    assert "clause alpha must be exact" in pack["text"]
    assert shared_context.PINNED_SOURCES_HEADING in pack["text"]
    # A tight pin budget skips the auto-detected spec instead of truncating it mid-clause.
    tight = shared_context.build_shared_context_pack(
        "scope-pin-tight", str(proj), ["src/app.py"], budget_chars=4000, pin_budget_chars=8, use_cache=False,
        goal="Implement the service per REF-SPEC.md",
    )
    assert tight["pinned_sources"] == []
    assert "clause alpha must be exact" not in tight["text"]
    assert shared_context.PINNED_SOURCES_HEADING not in tight["text"]
    assert any("over pin budget" in s for s in tight["pin_skipped"])


# --------------------------------------------------------------------------- #
# 2. Primary Lean Direct Graph: Builder -> Verifier -> Close, zero coordinator
# --------------------------------------------------------------------------- #


def _complete_builder(env, sid: str, step_id: int, session: str, *, summary: str) -> None:
    step = bus.step_get(env.conn, sid, step_id) or {}
    attempt = max(1, int(step.get("attempt") or 1))
    evidence_cmd = str(step.get("evidence_cmd") or "pytest -q").strip() or "pytest -q"
    bus.artifact_add(
        env.conn, sid, session, f"builder-{step_id}-a{attempt}.diff",
        type_value="delta", body="diff --git a/impl.py b/impl.py", step_id=step_id, attempt=attempt,
    )
    bus.evidence_record(env.conn, sid, step_id, attempt, session, evidence_cmd, 0, git_tree_sha=f"t{attempt}")
    res = bus.step_submit(
        env.conn, sid, step_id, session, "done", summary=summary,
        files_changed=["impl.py"], git_tree_sha=f"t{attempt}",
    )
    assert res.get("status") in ("done", "waiting"), res


def test_primary_launch_needs_coordinator_false_runs_direct_baton_and_verbatim_pin(env, monkeypatch):
    proj = env.project
    spec_text = (
        "# Cohesive Service SPEC\n"
        "- S1: API returns 200 on /health\n"
        "- S4(b): check idempotency key before range validation\n"
        "- S13: escape dynamic report output\n"
    )
    (proj / "SERVICE-SPEC.md").write_text(spec_text, encoding="utf-8")
    (proj / "impl.py").write_text("VALUE = 1\n", encoding="utf-8")

    launch = _tool(
        tools.hive_scope,
        {
            "action": "launch",
            "goal": "Build the cohesive service exactly to SERVICE-SPEC.md",
            "wait": False,
            "project_root": str(proj),
            "needs_coordinator": False,
            "topology": "sequential",
            "pin_sources": ["SERVICE-SPEC.md"],
            "steps": [
                {
                    "name": "builder-1",
                    "role": "coder",
                    "persona": "cohesive-builder",
                    "objective": "Implement the service per SERVICE-SPEC.md",
                    "paths": ["impl.py"],
                    "spec_sections": ["S1", "S4b", "S13"],
                    "evidence_cmd": "python -c \"print('ok')\"",
                },
                {
                    "name": "verifier-1",
                    "role": "verifier",
                    "objective": "Independently verify SERVICE-SPEC.md obligations",
                    "depends_on_indices": [0],
                },
            ],
        },
    )
    assert launch["ok"] is True, launch
    assert launch["needs_coordinator"] is False
    assert launch["topology"] == "sequential"
    assert launch["pin_sources"] == ["SERVICE-SPEC.md"]
    assert launch["profile"]["source"] == "primary_direct"
    sid = launch["scope_id"]
    lp = json.loads((bus.scope_get(env.conn, sid) or {}).get("loop_spec_json") or "{}")
    assert lp["needs_coordinator"] is False and lp["launch_mode"] == "primary_direct"
    assert lp["pin_sources"] == ["SERVICE-SPEC.md"]
    steps = env.conn.execute("SELECT * FROM steps WHERE scope_id=? ORDER BY step_id", (sid,)).fetchall()
    assert len(steps) == 2
    b_row = dict(steps[0])
    v_row = dict(steps[1])
    assert b_row["role_profile"] == "coder" and v_row["role_profile"] == "verifier"
    assert str(v_row["depends_on_json"]) not in ("", "[]")
    b_pkt = json.loads(b_row["work_packet_json"] or "{}")
    assert b_pkt.get("persona") == "cohesive-builder"
    assert b_pkt.get("spec_sections") == ["S1", "S4b", "S13"]
    # No coordinator was spawned at launch.
    coord_rows = env.conn.execute(
        "SELECT * FROM steps WHERE scope_id=? AND LOWER(role_profile) IN ('coordinator','lead')", (sid,)
    ).fetchall()
    assert coord_rows == []
    roster_coord = env.conn.execute(
        "SELECT * FROM roster WHERE scope_id=? AND LOWER(role_profile) IN ('coordinator','lead')", (sid,)
    ).fetchall()
    assert roster_coord == []

    # Verbatim pin mounted in compiled builder + verifier packets (Stratum 1).
    b_prompt = work_packet.compile_work_packet(env.conn, sid, b_row)
    assert shared_context.PACK_HEADING in b_prompt
    assert shared_context.PINNED_SOURCES_HEADING in b_prompt
    assert spec_text.strip() in b_prompt
    assert "never paraphrase" in b_prompt.lower()
    s1 = radix.stratum1_block(project_root=str(proj), shared_pack=shared_context.packet_section(
        env.conn, sid, str(proj), shared_context.scope_target_paths(env.conn, sid)
    ))
    assert spec_text.strip() in s1

    spawn_calls: list[int] = []

    def fake_spawn(ctx_arg, conn_arg, scope_arg, step_id, **overrides):
        spawn_calls.append(int(step_id))
        step = bus.step_get(conn_arg, scope_arg, int(step_id)) or {}
        role = str(step.get("role_profile") or "coder")
        lane = str(step.get("lane_key") or step.get("name") or f"step-{step_id}")
        sess = f"{lane}-sess-{int(step_id)}"
        bus.roster_upsert(
            conn_arg, scope_arg, sess, role_name=lane, role_profile=role,
            parent_session=PRIMARY, state="active",
        )
        claimed = bus.step_claim_cas(
            conn_arg, scope_arg, sess, role_name=lane, lane_key=lane, step_id=int(step_id)
        )
        assert claimed is not None, f"fake_spawn could not claim step #{step_id}"
        return {"ok": True, "launched": True, "step_id": int(step_id), "child_session": sess}

    monkeypatch.setattr(outer_loop, "spawn_step", fake_spawn)
    integrate_calls: list[str] = []

    def fake_integrate(conn_arg, scope_arg, *, bus_root="", project_root=""):
        integrate_calls.append(str(scope_arg))
        return {"ok": True, "applied": True, "apply_method": "test_spy", "landed_count": 1}

    monkeypatch.setattr(worktree_handback, "integrate_scope_worktrees", fake_integrate)

    b_sess = str(b_row.get("child_session") or "").strip()
    if not b_sess:
        # Real launch spawn via fake host may leave placeholder session; claim/create deterministic one.
        b_sess = "builder-1-launch-sess"
        bus.roster_upsert(
            env.conn, sid, b_sess, role_name="builder-1", role_profile="coder",
            parent_session=PRIMARY, state="active",
        )
        bus.step_claim_cas(env.conn, sid, b_sess, role_name="builder-1", lane_key="builder-1", step_id=int(b_row["step_id"]))
    _complete_builder(env, sid, int(b_row["step_id"]), b_sess, summary="builder-1 implemented spec")
    res_down = outer_loop.on_step_completed(env.ctx, env.conn, sid, int(b_row["step_id"]))
    assert res_down.get("action") == "baton_dispatched_downstream", res_down
    assert spawn_calls == [int(v_row["step_id"])], spawn_calls
    assert int(v_row["step_id"]) in (res_down.get("dispatched_step_ids") or [])
    v_after = bus.step_get(env.conn, sid, int(v_row["step_id"])) or {}
    v_sess = str(v_after.get("child_session") or "verifier-1-sess")
    v_prompt = work_packet.compile_work_packet(env.conn, sid, v_after)
    assert spec_text.strip() in v_prompt

    verdict = bus.verdict_record(env.conn, sid, int(b_row["step_id"]), 1, v_sess, "PASS", body="all obligations verified")
    assert verdict.get("ok") is not False
    bus.step_submit(env.conn, sid, int(v_row["step_id"]), v_sess, "done", summary="PASS: obligations verified")
    res_close = outer_loop.on_step_completed(env.ctx, env.conn, sid, int(v_row["step_id"]))
    assert res_close.get("action") == "baton_verified_close", res_close
    assert res_close.get("closed") is True and res_close.get("verified") is True
    scope_after = bus.scope_get(env.conn, sid) or {}
    assert scope_after.get("state") == "closed"
    # Zero @coordinator spawns/steps across the whole lifecycle.
    assert all(
        str((bus.step_get(env.conn, sid, int(sc)) or {}).get("role_profile") or "").lower() not in ("coordinator", "lead")
        for sc in spawn_calls
    )
    assert env.conn.execute("SELECT COUNT(*) FROM steps WHERE scope_id=? AND LOWER(role_profile)='coordinator'", (sid,)).fetchone()[0] == 0
    assert len(integrate_calls) == 1 and integrate_calls[0] == sid
    assert any("scope_closed" in msg for _, msg in env.ctx.injected)
    # Primary packet teaches the slim v31 contract: one launch call, steps omitted, resume on wait.
    guide = primary_packet.guidance({"goal": "x"})
    assert "[maker -> verifier]" in guide and "Omit steps" in guide
    assert "pin_sources" in guide and "continue_wait" in guide


def test_primary_launch_needs_coordinator_true_spawns_coordinator(env):
    launch = _tool(
        tools.hive_scope,
        {
            "action": "launch",
            "goal": "Multi-workstream platform migration across coupled subsystems",
            "wait": False,
            "project_root": str(env.project),
            "needs_coordinator": True,
            "coordinator_opt_in": True,
            "topology": "parallel",
            "profile": "P5",
        },
    )
    assert launch["ok"] is True, launch
    assert launch["needs_coordinator"] is True
    assert launch["topology"] == "parallel"
    sid = launch["scope_id"]
    steps = env.conn.execute("SELECT * FROM steps WHERE scope_id=? ORDER BY step_id", (sid,)).fetchall()
    coord = [dict(r) for r in steps if str(r["role_profile"]).lower() == "coordinator"]
    assert coord, [dict(r) for r in steps]
    roster = [dict(r) for r in env.conn.execute("SELECT * FROM roster WHERE scope_id=?", (sid,)).fetchall()]
    assert any(str(r["role_profile"]).lower() == "coordinator" or str(r["role_name"]).lower() == "coordinator" for r in roster)
    assert launch["dispatch"]["role"] == "coordinator"


def test_primary_launch_honors_hard_project_yaml_override(env):
    _write_project_yaml(
        env.project,
        "needs_coordinator: true\norchestration_mode: hierarchical\n",
    )
    launch = _tool(
        tools.hive_scope,
        {
            "action": "launch",
            "goal": "Primary asks for direct but project.yaml pins managed hierarchical",
            "wait": False,
            "project_root": str(env.project),
            "needs_coordinator": False,
            "topology": "sequential",
            "profile": "P5",
            "steps": [{"name": "builder-1", "role": "coder", "objective": "do work"}],
            "auto_team": True,
        },
    )
    assert launch["ok"] is True, launch
    assert launch["needs_coordinator"] is True
    assert launch["topology"] == "hierarchical"
    lp = json.loads((bus.scope_get(env.conn, launch["scope_id"]) or {}).get("loop_spec_json") or "{}")
    assert lp["needs_coordinator"] is True and lp["topology"] == "hierarchical"


# --------------------------------------------------------------------------- #
# 3. Structural blocker promotes/replans mid-flight
# --------------------------------------------------------------------------- #


def test_structural_blocker_promotes_primary_direct_scope_to_coordinator(env, monkeypatch):
    proj = env.project
    (proj / ".swarm" / "brain").mkdir(parents=True, exist_ok=True)
    sid = "sw-v29-promote"
    bus.scope_open(
        env.conn,
        root_swarm_id=sid,
        scope_id=sid,
        owner_session=PRIMARY,
        tier="B",
        vision_anchor={"goal": "Ship one cohesive service"},
        loop_spec={
            "project_root": str(proj),
            "tier": "B",
            "needs_coordinator": False,
            "launch_mode": "primary_direct",
            "chore_sweep": False,
        },
    )
    b_sess = "builder-blocked-sess"
    bus.roster_upsert(
        env.conn, sid, b_sess, role_name="builder-1", role_profile="coder",
        parent_session=PRIMARY, state="active",
    )
    step_id = bus.step_create(
        env.conn, sid, name="builder-1", role_profile="coder", lane_key="builder-1",
        work_packet={"objective": "Build the cohesive service"},
    )
    bus.step_claim_cas(env.conn, sid, b_sess, role_name="builder-1", lane_key="builder-1", step_id=step_id)
    blocker_msg = "Architectural decomposition required: two coupled subsystems need separate owners"
    posted = _tool(
        tools.hive_post,
        {"kind": "blocker", "to": "all", "message": blocker_msg},
        sid=b_sess,
    )
    assert posted.get("ok") is True, posted
    # Mark the builder blocked (hive_submit outcome='blocked') so the outer loop sees the friction.
    submit_out = _tool(
        tools.hive_submit,
        {"outcome": "blocked", "summary": blocker_msg, "step_id": step_id},
        sid=b_sess,
    )
    assert submit_out.get("ok") is not False, submit_out

    spawn_calls: list[int] = []

    def fake_spawn(ctx_arg, conn_arg, scope_arg, step_id_arg, **overrides):
        spawn_calls.append(int(step_id_arg))
        step = bus.step_get(conn_arg, scope_arg, int(step_id_arg)) or {}
        role = str(step.get("role_profile") or "coder")
        lane = str(step.get("lane_key") or step.get("name") or f"step-{step_id_arg}")
        sess = f"{lane}-promoted-sess"
        bus.roster_upsert(
            conn_arg, scope_arg, sess, role_name=lane, role_profile=role,
            parent_session=PRIMARY, state="active",
        )
        bus.step_claim_cas(conn_arg, scope_arg, sess, role_name=lane, lane_key=lane, step_id=int(step_id_arg))
        return {"ok": True, "launched": True, "step_id": int(step_id_arg), "child_session": sess}

    monkeypatch.setattr(outer_loop, "spawn_step", fake_spawn)
    res = outer_loop.on_step_completed(env.ctx, env.conn, sid, step_id)
    assert res.get("action") == "promoted_to_coordinator", res
    assert res.get("trigger") in ("blocker_message", "blocked_step")
    coord_step_id = int(res.get("coordinator_step_id") or 0)
    assert coord_step_id > 0 and coord_step_id in spawn_calls
    coord_row = bus.step_get(env.conn, sid, coord_step_id) or {}
    assert str(coord_row.get("role_profile") or "").lower() == "coordinator"
    coord_pkt = json.loads(coord_row.get("work_packet_json") or "{}")
    assert coord_pkt.get("promotion") is True
    assert "NOTES.md" in str(coord_pkt.get("notes_path") or "")
    notes_path = Path(str(res.get("notes_path") or ""))
    assert notes_path.is_file(), res
    notes_text = notes_path.read_text(encoding="utf-8")
    assert blocker_msg in notes_text and "Ship one cohesive service" in notes_text
    lp = json.loads((bus.scope_get(env.conn, sid) or {}).get("loop_spec_json") or "{}")
    assert lp["needs_coordinator"] is True and lp["launch_mode"] == "promoted"
    assert lp["promotion"]["coordinator_step_id"] == coord_step_id
    # A duplicate outer-loop call must not spawn a second coordinator.
    res2 = outer_loop.on_step_completed(env.ctx, env.conn, sid, step_id)
    assert res2.get("action") != "promoted_to_coordinator"
    assert spawn_calls.count(coord_step_id) == 1
