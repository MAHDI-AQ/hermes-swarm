"""Wave 28.18B — middleware/skills surface verification.

Hermetic tests: throwaway ``HERMES_HOME`` / SQLite bus, zero LLM/network calls.

| behaviour | test |
|---|---|
| both bundled skills pass the L3 executable linter + 10 reference cards ship | ``test_skills_are_l3_executable_and_ship_ten_reference_cards`` |
| ``register(ctx)`` adds read-only skills + ``tool_request`` middleware | ``test_register_exposes_namespaced_skills_and_tool_request_middleware`` |
| ``tool_request`` virtualizes project-root paths into the worktree + traces it | ``test_tool_request_virtualizes_paths_and_populates_middleware_trace`` |
| ``tool_request`` repairs role-as-tool calls into ``hive_spawn`` | ``test_tool_request_repairs_role_as_tool_to_hive_spawn`` |
| 60KB terminal output spills to raw_logs with a <=3KB failure digest | ``test_transform_terminal_output_spills_and_returns_3kb_failure_digest`` |
| ``log_spill_threshold_chars=0`` disables the spill | ``test_log_spill_threshold_zero_disables_spill`` |
| external IaC mutation staged as a non-error ``staged_in_outbox`` confirmation | ``test_external_mutation_staged_in_outbox_confirmation`` |
| pre_tool fallback stages IaC mutation when middleware did not run | ``test_pre_tool_fallback_stages_iac_mutation_to_outbox`` |
| post_compaction restores the active seat capsule in the next context | ``test_post_compaction_restores_active_seat_capsule`` |
"""

from __future__ import annotations

import contextlib
import json
from pathlib import Path

import pytest

from _kit import PLUGIN_DIR, load

bus = load("bus")
tools = load("tools")
init = load("__init__")
rs = load("runtime_state")
brain = load("_brain.__init__")
recitation = load("_brain.recitation")
shift_ritual = load("_brain.shift_ritual")
crystallizer = load("_spaces.crystallizer")
mw = load("_hooks.middleware")
pre_tool = load("_hooks.pre_tool")
post_tool = load("_hooks.post_tool")

CARD_NAMES = (
    "01-topologies-and-workstreams.md",
    "02-file-brain-and-long-horizon.md",
    "03-board-v2-messaging-and-mentions.md",
    "04-all-worlds-workflows-and-casting.md",
    "05-se-ssh-tdd-and-prs.md",
    "06-devops-iac-and-sre.md",
    "07-verification-rubrics-and-documents.md",
    "08-spaces-customization-and-wiki.md",
    "09-hygiene-security-and-stewards.md",
    "10-surfaces-cli-ui-and-gateways.md",
)


class _FakeCtx:
    def __init__(self, cwd: Path) -> None:
        self._cwd = str(cwd)
        self.config: dict = {}
        self.tools: list[dict] = []
        self.hooks: dict[str, object] = {}
        self.commands: dict[str, dict] = {}
        self.skills: dict[str, dict] = {}
        self.skill_calls: list[tuple] = []
        self.middlewares: dict[str, list] = {}
        self.sections: dict[str, object] = {}

    def get_config(self, key: str, default=None):
        return self.config.get(key, default)

    def session_cwd(self) -> str:
        return self._cwd

    def register_tool(self, *, name, toolset="", schema=None, handler=None, **_kw):
        self.tools.append({"name": name, "toolset": toolset, "schema": schema, "handler": handler})

    def register_hook(self, name, fn):
        self.hooks[name] = fn

    def register_command(self, name, fn, **kwargs):
        self.commands[name] = {"fn": fn, **kwargs}

    def register_middleware(self, kind, fn, **_kw):
        self.middlewares.setdefault(str(kind), []).append(fn)

    def register_skill(self, name, path, description="", frontmatter=None):
        self.skill_calls.append((name, Path(path), description, frontmatter))
        # Mirrors the host: bare plugin skill names are exposed read-only as
        # ``<plugin_name>:<name>`` and never copied into $HERMES_HOME/skills.
        self.skills[f"hermes-swarm:{name}"] = {"path": Path(path), "description": description, "frontmatter": frontmatter}

    def register_system_prompt_section(self, name, fn, **kwargs):
        self.sections[name] = fn

    def on_unload(self, fn):
        pass


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_SWARM_DATA_DIR", str(tmp_path / "plugin-data"))
    monkeypatch.delenv("SWARM_LEASE_DIR", raising=False)
    monkeypatch.delenv("HERMES_SWARM_LEASE_DIR", raising=False)
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    tools.set_ctx(None)
    init._PLUGIN_CTX = None  # noqa: SLF001
    recitation.reset_state()
    shift_ritual.reset_state()
    mw.reset_middleware_trace()
    recitation.set_setting("log_spill_threshold_chars", None)
    conn = bus.connect(db)
    yield {"db": db, "conn": conn, "tmp": tmp_path}
    recitation.set_setting("log_spill_threshold_chars", None)
    mw.reset_middleware_trace()
    tools.set_ctx(None)
    init._PLUGIN_CTX = None  # noqa: SLF001
    bus.close_pooled(db)


def _setup_worker(
    env,
    *,
    scope_id: str,
    session_id: str,
    role: str = "coder",
    worktree: bool = False,
):
    conn = env["conn"]
    tmp = env["tmp"]
    project = tmp / f"proj-{scope_id}"
    project.mkdir(parents=True, exist_ok=True)
    bdir = str(project / ".swarm" / "brain")
    bus.scope_open(
        conn,
        root_swarm_id=scope_id,
        owner_session="primary",
        tier="B",
        vision_anchor={"goal": "Ship the deliverable", "constraints": "stay in scope"},
        scope_id=scope_id,
        loop_spec={"project_root": str(project), "cwd": str(project), "opt_in": True},
    )
    wt_path = ""
    if worktree:
        wt_path = str(tmp / f"wt-{scope_id}")
        Path(wt_path).mkdir(parents=True, exist_ok=True)
        (Path(wt_path) / "src" / "auth").mkdir(parents=True, exist_ok=True)
    bus.roster_upsert(
        conn,
        scope_id,
        session_id,
        role_name=session_id,
        role_profile=role,
        parent_session="primary",
        worktree_path=wt_path,
    )
    step_id = bus.step_create(
        conn,
        scope_id,
        name=f"{session_id}-lane",
        role_profile=role,
        lane_key=f"{session_id}-lane",
        work_packet={
            "objective": "Rotate refresh tokens safely",
            "project_root": str(project),
            "worktree_path": wt_path,
            "workstream": "auth",
        },
    )
    bus.step_claim_cas(conn, scope_id, session_id, role_name=session_id, lane_key=f"{session_id}-lane")
    lease = brain.create_lease(
        None,
        scope_id,
        step_id,
        role,
        ws_slug="auth",
        objective="Rotate refresh tokens safely",
        allowed_paths=["src/auth/**", "tests/auth/**"],
        reporting_line="@lead (auth)",
        checklist=[{"item": "Implement rotation", "done": False, "proof": ""}],
    )
    assert lease["ok"], lease
    lease_dir = lease["lease_dir"]
    step_row = bus.step_get(conn, scope_id, step_id) or {}
    pkt = json.loads(step_row.get("work_packet_json") or "{}")
    pkt.update(
        {
            "brain_lease_dir": lease_dir,
            "brain_project_dir": bdir,
            "brain_seat_tier": "worker",
            "worktree_path": wt_path,
        }
    )
    conn.execute(
        "UPDATE steps SET work_packet_json=? WHERE scope_id=? AND step_id=?",
        (json.dumps(pkt), scope_id, step_id),
    )
    conn.commit()
    return {
        "scope_id": scope_id,
        "step_id": step_id,
        "project": project,
        "worktree": Path(wt_path) if wt_path else None,
        "lease_dir": lease_dir,
    }


# ── 1. Skills v2: L3 executable bundled skills + 10 reference cards ──────────
def test_skills_are_l3_executable_and_ship_ten_reference_cards():
    for name in ("swarm", "swarm-cooperation"):
        path = PLUGIN_DIR / "skills" / name / "SKILL.md"
        text = path.read_text(encoding="utf-8")
        lint = crystallizer.lint_skill_markdown(text, name=name)
        assert lint["ok"] is True and lint["level"] == "L3", lint
        assert lint["has_executable_example"] and lint["has_io_shape"] and lint["has_anti_patterns"]
        assert lint["section_count"] <= 3
        assert lint["warning_codes"] == [], lint
    refs = PLUGIN_DIR / "skills" / "swarm" / "references"
    for card in CARD_NAMES:
        p = refs / card
        assert p.is_file(), card
        assert len(p.read_text(encoding="utf-8")) > 400, card


# ── 2. Registration: read-only namespaced skills + tool_request middleware ───
def test_register_exposes_namespaced_skills_and_tool_request_middleware(env):
    ctx = _FakeCtx(env["tmp"])
    init.register(ctx)
    calls = {name: (path, desc, fm) for name, path, desc, fm in ctx.skill_calls}
    assert set(calls) == {"swarm", "swarm-cooperation"}
    assert "hermes-swarm:swarm" in ctx.skills and "hermes-swarm:swarm-cooperation" in ctx.skills
    for name, (path, desc, fm) in calls.items():
        assert path == PLUGIN_DIR / "skills" / name / "SKILL.md" and path.is_file()
        assert desc and fm and fm.get("version")
    assert ctx.middlewares.get("tool_request") == [mw.on_tool_request]
    # Existing 20-hook + 9-tool contract stays untouched.
    assert len(ctx.hooks) == 29 and len(ctx.tools) == 9


# ── 3. tool_request path virtualization + middleware_trace ───────────────────
def test_tool_request_virtualizes_paths_and_populates_middleware_trace(env):
    setup = _setup_worker(env, scope_id="sc2818b-virt", session_id="w-virt", worktree=True)
    project = setup["project"]
    worktree = setup["worktree"]
    assert worktree is not None
    target = project / "src" / "auth" / "rotate.py"
    res = mw.on_tool_request(
        tool_name="read_file",
        args={"path": str(target)},
        session_id="w-virt",
    )
    assert isinstance(res, dict), res
    raw_path = str(res["args"]["path"]).replace("\\", "/")
    assert raw_path == (worktree / "src" / "auth" / "rotate.py").as_posix()
    assert res["source"] == "hermes-swarm" and res["name"] == "path_virtualization"

    trace = mw.get_middleware_trace("w-virt")
    assert trace and trace[-1]["changed"] is True
    assert any(e.get("name") == "path_virtualization" for e in trace[-1]["entries"])

    # Patch edit lists are virtualized too; unrelated/outside paths stay untouched.
    res_edit = mw.on_tool_request(
        tool_name="multi_edit",
        args={"edits": [{"file_path": str(target), "old": "a", "new": "b"}], "path": "relative/ok.py"},
        session_id="w-virt",
    )
    assert str(res_edit["args"]["edits"][0]["file_path"]).replace("\\", "/") == (
        worktree / "src" / "auth" / "rotate.py"
    ).as_posix()
    assert res_edit["args"]["path"] == "relative/ok.py"

    # Host-supplied middleware_trace is audited in the same store.
    mw.audit_host_trace("w-virt", "read_file", [{"source": "hermes-swarm", "name": "path_virtualization"}])
    assert any(rec["source"] == "host" for rec in mw.get_middleware_trace("w-virt"))


# ── 4. role-as-tool repair through the middleware ────────────────────────────
def test_tool_request_repairs_role_as_tool_to_hive_spawn(env):
    _setup_worker(env, scope_id="sc2818b-role", session_id="w-role")
    res = mw.on_tool_request(
        tool_name="tool_call",
        args={"calls": [{"name": "coder", "arguments": {"brief": "Implement token rotation", "objective": "rotate"}}]},
        session_id="w-role",
    )
    assert isinstance(res, dict), res
    call = res["args"]["calls"][0]
    assert call["name"] == "hive_spawn"
    assert call["arguments"]["role"] == "coder"
    assert call["arguments"]["name"] == "coder"
    assert call["arguments"]["brief"] == "Implement token rotation"
    res_trace = mw.get_middleware_trace("w-role")[-1]["entries"]
    assert any(e.get("name") == "role_as_tool_repair" for e in res_trace)


# ── 5. transform_terminal_output 60KB -> <=3KB failure digest ────────────────
def test_transform_terminal_output_spills_and_returns_3kb_failure_digest(env):
    setup = _setup_worker(env, scope_id="sc2818b-spill", session_id="w-spill")
    lease = Path(setup["lease_dir"])
    failure_lines = [f"FAILED tests/test_auth.py::test_case_{i} AssertionError: token {i}" for i in range(120)]
    filler = [f"collected line {i}: " + ("x" * 60) for i in range(900)]
    big = "\n".join(filler[:200] + failure_lines + filler[200:])
    assert len(big) > 60000
    assert mw.get_spill_threshold() == 12000

    digest = post_tool._on_transform_terminal_output(
        command="pytest -q tests/test_auth.py",
        output=big,
        returncode=1,
        task_id="w-spill",
        tool_call_id="tc-spill-1",
    )
    assert isinstance(digest, str) and digest.strip()
    assert len(digest) <= mw.MAX_DIGEST_CHARS <= 3072
    assert "FAILED tests/test_auth.py::test_case_0" in digest
    assert "cmd_001.log" in digest
    raw_log = lease / "raw_logs" / "cmd_001.log"
    assert raw_log.is_file() and raw_log.read_text(encoding="utf-8") == big

    # Second spill gets the next sequence file; small outputs pass through untouched.
    digest2 = post_tool._on_transform_terminal_output(
        command="pytest -q", output=big, returncode=1, task_id="w-spill", tool_call_id="tc-spill-2"
    )
    assert "cmd_002.log" in str(digest2)
    assert (lease / "raw_logs" / "cmd_002.log").is_file()
    assert post_tool._on_transform_terminal_output(
        command="pytest -q", output="ok\n", returncode=0, task_id="w-spill", tool_call_id="tc-small"
    ) is None


# ── 6. threshold 0 = off ─────────────────────────────────────────────────────
def test_log_spill_threshold_zero_disables_spill(env):
    setup = _setup_worker(env, scope_id="sc2818b-off", session_id="w-off")
    big = "x" * 60000 + "\nERROR boom\n"
    recitation.set_setting("log_spill_threshold_chars", 0)
    assert post_tool._on_transform_terminal_output(
        command="pytest -q", output=big, returncode=1, task_id="w-off", tool_call_id="tc-off"
    ) is None
    raw_logs = Path(setup["lease_dir"]) / "raw_logs"
    assert not (raw_logs.exists() and list(raw_logs.glob("cmd_*.log")))


# ── 7. external mutation staged in outbox (middleware confirmation) ──────────
def test_external_mutation_staged_in_outbox_confirmation(env):
    setup = _setup_worker(env, scope_id="sc2818b-outbox", session_id="w-outbox")
    project = setup["project"]
    res = mw.on_tool_request(
        tool_name="terminal",
        args={"command": "terraform apply -auto-approve"},
        session_id="w-outbox",
    )
    assert isinstance(res, dict), res
    new_cmd = res["args"]["command"]
    assert new_cmd.startswith("echo '") and "staged_in_outbox" in new_cmd
    assert "terraform apply" not in new_cmd  # the real mutation is neutralized
    records = list((project / ".swarm" / "outbox").glob("*.json"))
    assert len(records) == 1
    record = json.loads(records[0].read_text(encoding="utf-8"))
    assert record["requires_approval"] is True and record["status"] == "pending"
    assert record["command"] == "terraform apply -auto-approve"
    assert any(e.get("name") == "staged_in_outbox" for e in mw.get_middleware_trace("w-outbox")[-1]["entries"])
    # Read-only IaC/plan and ordinary commands are never staged.
    assert mw.on_tool_request(tool_name="terminal", args={"command": "terraform plan"}, session_id="w-outbox") is None
    assert mw.on_tool_request(tool_name="terminal", args={"command": "pytest -q"}, session_id="w-outbox") is None


# ── 8. pre_tool fallback stages the mutation as a non-error confirmation ─────
def test_pre_tool_fallback_stages_iac_mutation_to_outbox(env):
    setup = _setup_worker(env, scope_id="sc2818b-outbox2", session_id="w-outbox2")
    project = setup["project"]
    res = pre_tool._on_pre_tool_call(
        tool_name="terminal",
        args={"command": "kubectl delete pod api-0 -n prod"},
        session_id="w-outbox2",
        tool_call_id="tc-outbox-1",
    )
    assert isinstance(res, dict) and res.get("action") == "block"
    message = str(res.get("message") or "")
    payload = json.loads(message)
    assert payload["status"] == "staged_in_outbox" and payload["ok"] is True
    assert "requires_approval" in payload and payload["outbox_path"].startswith(".swarm/outbox/")
    assert (project / payload["outbox_path"]).is_file()
    assert "not executed" in payload["message"].lower()


# ── 9. post_compaction restores the active seat capsule ──────────────────────
def test_post_compaction_restores_active_seat_capsule(env):
    setup = _setup_worker(env, scope_id="sc2818b-capsule", session_id="w-capb")
    init._on_post_compaction(
        session_id="w-capb",
        kind="auto",
        reason="token budget",
        messages_removed=14,
    )
    ctx = init._on_pre_llm_call(session_id="w-capb", platform="subagent")
    text = str((ctx or {}).get("context") or "")
    assert "ACTIVE SEAT CAPSULE" in text
    assert "$SWARM_LEASE_DIR" in text and "COMPASS.md" in text
    assert setup["lease_dir"] in text
    assert "Rotate refresh tokens safely" in text
