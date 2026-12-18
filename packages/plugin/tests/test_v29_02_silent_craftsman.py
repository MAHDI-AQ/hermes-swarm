"""Wave 29.2 — "Silent Craftsman" workers: push-only context + 1-shot / auto-harvest submit.

Proves the Wave 29.2 acceptance gate:

* Leaf makers in structured modes receive push-only prompt context and schemas (steers,
  contracts and upstream digests mounted into the prompt; ``hive_inbox`` / ``hive_task``
  omitted from the leaf's micro-schemas and promoted direct tools), while coordinators,
  leads, judges and decentralized ``group_chat`` / ``handoff`` / ``blackboard`` peers keep them.
* A leaf builder completes multi-file work with **0 ``hive_inbox`` calls, 0 ``hive_task``
  calls, and ``<= 1`` ``hive_submit`` call per step**: omitted files are inferred from
  ``git status``, ``CHECKLIST.json`` items auto-flip done when the evidence oracle exits 0,
  and the evidence command auto-executes inside ``hive_submit(done)``.
* Implicit turn-end auto-harvest (``pre_verify`` + ``subagent_stop``) commits and harvests a
  verified leaf's deliverables without an extra nag turn or a ``hive_submit`` call, and
  never loses deliverables.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from _kit import load

bus = load("bus")
tools = load("tools")
init = load("__init__")
schemas = load("schemas")
work_packet = load("_runner.work_packet")
hermes_bridge = load("_runner.hermes_bridge")
loop_driver = load("loop_driver")
brain = load("_brain.__init__")
lease_desk = load("_brain.lease_desk")
runtime_state = load("runtime_state")
watchdog = load("watchdog")
submit_mod = load("_tools.submit")

VERIFY_SCRIPT = (
    "from pathlib import Path\n"
    "import sys\n"
    "ok = all((Path(n).is_file() and Path(n).read_text(encoding='utf-8').strip()) "
    "for n in ('app.py', 'extra.py'))\n"
    "print('verified' if ok else 'missing deliverables')\n"
    "sys.exit(0 if ok else 1)\n"
)


class _FakeCtx:
    def __init__(self) -> None:
        self.tools: list[dict] = []
        self.hooks: dict[str, object] = {}
        self.commands: dict[str, dict] = {}
        self.skills: dict[str, object] = {}
        self.prompt_sections: dict[str, object] = {}
        self.injected: list[tuple[str, str]] = []
        self.dispatched: list[tuple[str, dict]] = []
        self.fail_inject = False
        self.config: dict[str, object] = {"chore_sweep": False, "claims_enforce": "refuse"}

    def get_config(self, key: str, default=None):
        return self.config.get(key, default)

    def register_tool(self, *, name, toolset, schema, handler):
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
        pass

    def on_unload(self, fn):
        pass

    def inject_message(self, content, *, session_key=""):
        if self.fail_inject:
            return False
        self.injected.append((session_key, content))
        return True

    def dispatch_tool(self, name, args=None, *, session_id=""):
        args = dict(args or {})
        self.dispatched.append((name, args))
        return json.dumps({"ok": True, "subagent_id": f"sa-{len(self.dispatched)}"})

    def session_cwd(self):
        return ""


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_SWARM_DATA_DIR", str(tmp_path / "plugin-data"))
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    try:
        loop_driver.reset_runtime_for_start()
    except Exception:
        pass
    ctx = _FakeCtx()
    init.register(ctx)
    tools.set_ctx(ctx)
    init._PLUGIN_CTX = ctx
    conn = bus.connect(db, pooled=False)
    watchdog.reset_state_for_tests()
    yield SimpleNamespace(home=tmp_path, db=db, conn=conn, ctx=ctx)
    watchdog.reset_state_for_tests()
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


def _make_repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=root, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "v29@test.local"], cwd=root, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "V29 Test"], cwd=root, check=True, capture_output=True)
    (root / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    (root / "verify_check.py").write_text(VERIFY_SCRIPT, encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=root, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=root, check=True, capture_output=True)
    return root


def _edit_deliverables(root: Path) -> list[str]:
    (root / "app.py").write_text("VALUE = 2\nprint('ledger')\n", encoding="utf-8")
    (root / "extra.py").write_text("EXTRA = True\n", encoding="utf-8")
    bus.invalidate_git_sha_cache(str(root))
    return [str(root / "app.py"), str(root / "extra.py")]


def _seed_worker(
    env,
    *,
    sid: str,
    session: str,
    project: Path,
    topology: str = "parallel",
    checklist: list[dict] | None = None,
    depends_on: list[int] | None = None,
    contract: dict | None = None,
    evidence_cmd: str = "python verify_check.py",
):
    conn = env.conn
    bus.scope_open(
        conn,
        root_swarm_id=sid,
        scope_id=sid,
        owner_session="primary-owner",
        tier="B",
        vision_anchor={"goal": "Ship a cohesive multi-file build"},
        loop_spec={"project_root": str(project), "topology": topology, "tier": "B"},
    )
    brain.ensure_project_brain(project, primary_session="primary-owner", domain="general")
    bus.roster_upsert(
        conn,
        sid,
        session,
        role_name="builder-1",
        role_profile="coder",
        parent_session="primary-owner",
        state="active",
        allowed_paths=[str(project / "**")],
    )
    pkt: dict = {
        "objective": "Create app.py and extra.py deliverables",
        "project_root": str(project),
        "allowed_paths": ["app.py", "extra.py"],
        "workstream": "build",
    }
    if contract:
        pkt.update(contract)
    step_id = bus.step_create(
        conn,
        sid,
        name="builder-1",
        role_profile="coder",
        lane_key="builder-1",
        depends_on=depends_on,
        evidence_cmd=evidence_cmd,
        work_packet=pkt,
    )
    bus.step_claim_cas(conn, sid, session, role_name="builder-1", lane_key="builder-1", step_id=step_id)
    lease_dir = ""
    if checklist is not None:
        lease = brain.create_lease(
            None,
            sid,
            step_id,
            "coder",
            ws_slug="build",
            objective="Create app.py and extra.py deliverables",
            allowed_paths=["app.py", "extra.py"],
            reporting_line="@lead (build)",
            checklist=checklist,
        )
        assert lease["ok"], lease
        lease_dir = str(lease["lease_dir"])
        step_row = bus.step_get(conn, sid, step_id) or {}
        stored = json.loads(step_row.get("work_packet_json") or "{}")
        stored["brain_lease_dir"] = lease_dir
        stored["brain_project_dir"] = str(project / ".swarm" / "brain")
        stored["brain_seat_tier"] = "worker"
        conn.execute(
            "UPDATE steps SET work_packet_json=? WHERE scope_id=? AND step_id=?",
            (json.dumps(stored), sid, step_id),
        )
        conn.commit()
    return step_id, lease_dir


def _count_protocol_calls(monkeypatch) -> dict[str, int]:
    counts = {"hive_inbox": 0, "hive_task": 0, "hive_submit": 0}
    for name in list(counts):
        orig = getattr(tools, name)

        def _wrap(args, session_id="", _orig=orig, _name=name, **kwargs):
            counts[_name] += 1
            return _orig(args, session_id=session_id, **kwargs)

        monkeypatch.setattr(tools, name, _wrap)
    return counts


# ── 1. push-only context for structured leaf makers ──────────────────────────
def test_push_only_leaf_prompts_and_schemas_and_mode_gating(env):
    project = _make_repo(env.home / "repo1")
    sid, session = "sw-v2902-push", "leaf-push"
    # Upstream predecessor step with a produced artifact for the digest.
    bus.scope_open(
        env.conn,
        root_swarm_id=sid,
        scope_id=sid,
        owner_session="primary-owner",
        tier="B",
        vision_anchor={"goal": "Ship a cohesive multi-file build"},
        loop_spec={"project_root": str(project), "topology": "parallel", "tier": "B"},
    )
    bus.roster_upsert(
        env.conn, sid, "prev-1", role_name="upstream", role_profile="coder",
        parent_session="primary-owner", state="active",
    )
    prev = bus.step_create(env.conn, sid, name="upstream", role_profile="coder", lane_key="upstream")
    bus.step_claim_cas(env.conn, sid, "prev-1", role_name="upstream", lane_key="upstream", step_id=prev)
    bus.artifact_add(
        env.conn, sid, "prev-1", "upstream-schema.json", type_value="report",
        body='{"fields":["value"]}', meta={"paths": ["app.py"]}, step_id=prev, attempt=1,
    )
    bus.step_submit(env.conn, sid, prev, "prev-1", "done", summary="upstream ready", files_changed=["app.py"])

    bus.roster_upsert(
        env.conn, sid, session, role_name="builder-1", role_profile="coder",
        parent_session="primary-owner", state="active", allowed_paths=[str(project / "**")],
    )
    leaf = bus.step_create(
        env.conn,
        sid,
        name="builder-1",
        role_profile="coder",
        lane_key="builder-1",
        depends_on=[prev],
        evidence_cmd="python verify_check.py",
        work_packet={
            "objective": "Create app.py and extra.py deliverables",
            "project_root": str(project),
            "allowed_paths": ["app.py", "extra.py"],
            "required_fields": ["files_ready"],
            "contract_schema": {"required": ["files_ready"], "properties": {"files_ready": {"type": "boolean"}}},
        },
    )
    bus.step_claim_cas(env.conn, sid, session, role_name="builder-1", lane_key="builder-1", step_id=leaf)
    bus.post_msg(
        env.conn, sid, sender_session="primary-owner", sender_name="coordinator",
        kind="steer", body="@builder-1 keep the public API stable", to_session=session,
    )

    pkt = work_packet.compile_work_packet(env.conn, sid, leaf)
    assert "Push-only lane" in pkt
    assert "Contract required fields: files_ready" in pkt
    assert "Pushed steers" in pkt and "keep the public API stable" in pkt
    assert "Upstream predecessor digest" in pkt
    # Stratum 2 (seat-specific tail) never tells the leaf to poll inbox or manage tasks.
    tail = pkt.split("You are @", 1)[-1]
    assert "hive_inbox" not in tail and "hive_task" not in tail
    assert "do not poll the board" in tail
    assert "auto-harvests" in tail

    # Seat micro-schemas: push-only worker omits hive_inbox/hive_task, keeps hive_submit/hive_post.
    push_names = [s["name"] for s in schemas.micro_schemas_for_seat("worker", push_only=True)]
    assert "hive_inbox" not in push_names and "hive_task" not in push_names
    assert "hive_submit" in push_names and "hive_post" in push_names
    assert len([s for s in schemas.micro_schemas_for_seat("worker", push_only=True) if s]) >= 2
    # Default peer/manager seats keep the polling/management tools.
    peer_names = [s["name"] for s in schemas.micro_schemas_for_seat("worker")]
    assert "hive_inbox" in peer_names and "hive_task" in peer_names
    for seat in ("coordinator", "lead", "primary", "judge"):
        assert "hive_inbox" in [s["name"] for s in schemas.micro_schemas_for_seat(seat)]

    # Promoted direct tools: push-only leaf gets 5 tools, no hive_inbox / hive_task.
    pushed = hermes_bridge._permitted_direct_hive_names(
        "coder", ["swarm-leaf", "swarm-collab", "file", "terminal"], push_only=True
    )
    assert "hive_submit" in pushed and "hive_post" in pushed
    assert "hive_inbox" not in pushed and "hive_task" not in pushed
    assert "hive_inbox" in hermes_bridge._permitted_direct_hive_names("coder", push_only=False)
    coord = hermes_bridge._permitted_direct_hive_names("coordinator", None, push_only=False)
    assert "hive_inbox" in coord and "hive_task" in coord

    # Mode gating: structured modes push-only; coordinator/lead/judge/decentralized peers keep polling.
    scope_parallel = {"loop_spec_json": json.dumps({"topology": "parallel"})}
    scope_group = {"loop_spec_json": json.dumps({"topology": "group_chat"})}
    assert schemas.is_leaf_push_only(scope_parallel, {}, "coder") is True
    assert schemas.is_leaf_push_only({"loop_spec_json": json.dumps({"topology": "P4-Ring"})}, {}, "coder") is True
    assert schemas.is_leaf_push_only({"loop_spec_json": json.dumps({"topology": "pyramid"})}, {}, "coder") is True
    assert schemas.is_leaf_push_only(scope_parallel, {}, "coordinator") is False
    assert schemas.is_leaf_push_only(scope_parallel, {}, "verifier") is False
    for peer_mode in ("group_chat", "handoff", "blackboard"):
        assert schemas.is_push_only_leaf_mode(peer_mode) is False
        assert schemas.is_leaf_push_only({"loop_spec_json": json.dumps({"topology": peer_mode})}, {}, "coder") is False


# ── 2. frictionless 1-shot hive_submit: inferred files + auto checklist + auto oracle ──
def test_one_shot_submit_infers_files_flips_checklist_and_auto_verifies(env, monkeypatch):
    monkeypatch.setattr(submit_mod, "_fold_brain_lease", lambda *a, **k: {})
    project = _make_repo(env.home / "repo2")
    sid, session = "sw-v2902-oneshot", "leaf-oneshot"
    step_id, lease_dir = _seed_worker(
        env,
        sid=sid,
        session=session,
        project=project,
        checklist=[
            {"item": "Implement app.py", "done": False, "proof": ""},
            {"item": "Add extra.py", "done": False, "proof": ""},
        ],
    )
    _edit_deliverables(project)
    counts = _count_protocol_calls(monkeypatch)

    # ONE submit call, no files=, no evidence=, no checklist_completed=.
    res = json.loads(
        tools.hive_submit(
            {"scope_id": sid, "outcome": "done", "summary": "Built app.py and extra.py in one shot."},
            session_id=session,
        )
    )
    assert res.get("ok") is True, res
    assert res.get("status") == "done"
    assert res.get("auto_verified"), res
    assert sorted(json.loads(json.dumps(res.get("checklist_completed") or []))) == ["Add extra.py", "Implement app.py"]
    assert counts["hive_submit"] == 1 and counts["hive_inbox"] == 0 and counts["hive_task"] == 0

    # checklist items auto-flipped done with an oracle proof
    cl = lease_desk.read_checklist(lease_dir)
    assert cl and all(bool(it.get("done")) for it in cl), cl
    assert all("exited 0 on current tree" in str(it.get("proof") or "") for it in cl), cl

    # evidence row is exit-0, current-tree bound, and the step is done
    ev = env.conn.execute(
        "SELECT git_tree_sha, meta_json FROM artifacts WHERE scope_id=? AND step_id=? AND type='evidence' "
        "ORDER BY id DESC LIMIT 1",
        (sid, step_id),
    ).fetchone()
    assert ev is not None
    meta = json.loads(ev["meta_json"] or "{}")
    assert int(meta.get("returncode", -1)) == 0
    assert ev["git_tree_sha"] == tools._git_tree_sha(str(project))
    step_row = bus.step_get(env.conn, sid, step_id) or {}
    assert step_row.get("status") == "done"

    # inferred files are recorded on the completion message/attachment
    raw = env.conn.execute(
        "SELECT meta_json, body FROM artifacts WHERE scope_id=? AND step_id=? ORDER BY id DESC LIMIT 3",
        (sid, step_id),
    ).fetchall()
    joined = "\n".join(str(r["body"] or "") + str(r["meta_json"] or "") for r in raw)
    assert "app.py" in joined and "extra.py" in joined


# ── 3. implicit turn-end auto-harvest (no nag turn, no submit call, no lost work) ──
def test_implicit_turn_end_auto_harvest_pre_verify_and_subagent_stop(env, monkeypatch):
    monkeypatch.setattr(submit_mod, "_fold_brain_lease", lambda *a, **k: {})
    counts = _count_protocol_calls(monkeypatch)

    # (a) pre_verify end-of-turn: deliverables + oracle exit 0 -> harvested in Python, hook returns None.
    project = _make_repo(env.home / "repo3")
    sid, session = "sw-v2902-harvest", "leaf-harvest"
    step_id, lease_dir = _seed_worker(
        env,
        sid=sid,
        session=session,
        project=project,
        checklist=[{"item": "Implement app.py", "done": False, "proof": ""}],
    )
    changed = _edit_deliverables(project)
    out = init._on_pre_verify(
        session_id=session,
        attempt=0,
        final_response="Implemented app.py and extra.py; verification passes.",
        changed_paths=changed,
        coding=True,
    )
    assert out is None, f"unexpected nag turn: {out}"
    step_row = bus.step_get(env.conn, sid, step_id) or {}
    assert step_row.get("status") == "done"
    # Deliverables preserved on disk.
    assert (project / "app.py").read_text(encoding="utf-8").strip() == "VALUE = 2\nprint('ledger')"
    assert (project / "extra.py").read_text(encoding="utf-8").strip() == "EXTRA = True"
    cl = lease_desk.read_checklist(lease_dir)
    assert cl and all(it.get("done") for it in cl), cl
    assert counts["hive_submit"] == 0 and counts["hive_inbox"] == 0 and counts["hive_task"] == 0
    # Completion message/receipt lists the inferred deliverables.
    msg = env.conn.execute(
        "SELECT body FROM messages WHERE scope_id=? AND body LIKE '%app.py%' AND body LIKE '%extra.py%' "
        "ORDER BY id DESC LIMIT 1",
        (sid,),
    ).fetchone()
    assert msg is not None and "done" in str(msg["body"])

    # (b) subagent_stop end-of-turn with already-valid current-tree exit-0 evidence -> harvested, not failed.
    project2 = _make_repo(env.home / "repo4")
    sid2, session2 = "sw-v2902-stop", "leaf-stop"
    step2, _ = _seed_worker(
        env,
        sid=sid2,
        session=session2,
        project=project2,
        checklist=[{"item": "Implement app.py", "done": False, "proof": ""}],
    )
    _edit_deliverables(project2)
    tree_sha = tools._git_tree_sha(str(project2))
    bus.evidence_record(env.conn, sid2, step2, 1, session2, "python verify_check.py", 0, git_tree_sha=tree_sha)
    init._on_subagent_stop(
        parent_session_id="primary-owner",
        child_session_id=session2,
        child_role="coder",
        child_status="completed",
        child_summary="Done: app.py and extra.py verified.",
    )
    step_row2 = bus.step_get(env.conn, sid2, step2) or {}
    assert step_row2.get("status") == "done", step_row2
    assert (project2 / "app.py").read_text(encoding="utf-8").strip() == "VALUE = 2\nprint('ledger')"
    assert (project2 / "extra.py").read_text(encoding="utf-8").strip() == "EXTRA = True"
    assert counts["hive_submit"] == 0 and counts["hive_inbox"] == 0 and counts["hive_task"] == 0
