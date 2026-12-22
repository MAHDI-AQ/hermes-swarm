"""Wave 31.1B — Topic Space isolation, storage-guard exemption, effective_cwd & middleware guards.

Hermetic tests: throwaway ``HERMES_HOME``, temp SQLite bus, zero LLM/network calls.
"""

from __future__ import annotations

import contextlib
import json
from pathlib import Path
from typing import Any

import pytest

from _kit import load

bus = load("bus")
resolver = load("_spaces.resolver")
cascade = load("_spaces.cascade")
guard_paths = load("_guard.paths")
storage_paths = load("_guard.storage_paths")
spawn_mod = load("_runner.spawn")
shared_context = load("_runner.shared_context")
mw = load("_hooks.middleware")
rs = load("runtime_state")
tools = load("tools")
init = load("__init__")
brain_layout = load("_brain.layout")


@pytest.fixture()
def env(tmp_path, monkeypatch):
    home = tmp_path / "hermes_home"
    home.mkdir(parents=True, exist_ok=True)
    default_dir = home / "workspace"
    default_dir.mkdir(parents=True, exist_ok=True)
    for var in (
        "HERMES_SWARM_DATA_DIR",
        "HERMES_SWARM_PROJECT_STORAGE",
        "HERMES_CONVERSATION_ID",
        "HERMES_SESSION_CONVERSATION_ID",
        "SWARM_WORKSPACE_ROOT",
        "HERMES_SESSION_CWD",
        "HERMES_SWARM_DB_PATH",
        "HERMES_SWARM_DB",
        "HERMES_SWARM_BUS_DB",
        "SWARM_LEASE_DIR",
        "HERMES_SWARM_LEASE_DIR",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("HERMES_HOME", str(home))
    db = bus.db_path()
    monkeypatch.setenv("HERMES_SWARM_DB_PATH", str(db))
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    monkeypatch.setattr(rs, "_db_path", lambda: db)
    tools.set_ctx(None)
    init._PLUGIN_CTX = None  # noqa: SLF001
    cascade.invalidate_cascade_cache()
    shared_context.clear_cache()
    mw.reset_middleware_trace()
    conn = bus.connect(db)
    yield {"home": home, "default": default_dir, "tmp": tmp_path, "db": db, "conn": conn}
    mw.reset_middleware_trace()
    shared_context.clear_cache()
    cascade.invalidate_cascade_cache()
    tools.set_ctx(None)
    init._PLUGIN_CTX = None  # noqa: SLF001
    with contextlib.suppress(Exception):
        bus.close_pooled(db)
    with contextlib.suppress(Exception):
        bus.close_lineage_writer()


# ── 1. Topic Space root separation & lazy .swarm/ provisioning ────────────────


def test_spaces_root_moves_outside_plugin_data_and_provision_is_clean(env):
    home = env["home"]
    root = resolver.spaces_root(create=True)
    assert root.resolve() == (home / "swarm-spaces").resolve()
    assert "plugin-data" not in root.as_posix().lower()

    rec = resolver.create_topic_space(
        "Quarterly brief",
        conversation_id="conv-w1b-clean",
        base_db_path=env["db"],
    )
    assert rec["ok"] and rec["kind"] == "topic"
    sp = Path(rec["space_path"])
    assert sp.parent.resolve() == root.resolve()
    assert not (sp / "deliverables").exists()
    assert (sp / "sources").is_dir()
    # ZERO eager .swarm/ or 8 empty subdirectories stamped out!
    assert not (sp / ".swarm").exists()
    for sub in cascade.SWARM_SUBDIRS:
        assert not (sp / ".swarm" / sub).exists()


def test_cascade_ensure_swarm_tree_minimal_vs_full_and_lazy_subdir(env):
    proj = env["tmp"] / "proj-minimal"
    proj.mkdir(parents=True, exist_ok=True)
    sdir = cascade.ensure_swarm_tree(project_root=proj, minimal=True)
    assert sdir.is_dir()
    for sub in cascade.SWARM_SUBDIRS:
        assert not (sdir / sub).exists()
    assert not (sdir / "project.yaml").exists()

    # Lazy subdir helper creates only the specific requested directory.
    outbox = cascade.ensure_swarm_subdir(sdir, "outbox")
    assert outbox.is_dir()
    assert not (sdir / "wiki").exists()

    # Explicit minimal=False (used by /swarm init) still stamps out the full tree.
    full = cascade.ensure_swarm_tree(project_root=proj, minimal=False)
    for sub in cascade.SWARM_SUBDIRS:
        assert (full / sub).is_dir()
    assert (full / "project.yaml").is_file()


def test_legacy_persisted_topic_space_backward_compatibility(env):
    home = env["home"]
    legacy_dir = home / "plugin-data" / "hermes-swarm" / "spaces" / "20261201-legacy-a1b2c3"
    legacy_dir.mkdir(parents=True, exist_ok=True)
    (legacy_dir / "deliverables").mkdir(exist_ok=True)
    (legacy_dir / "deliverables" / "memo.md").write_text("legacy note\n", encoding="utf-8")

    bus.space_binding_set(
        "conv-w1b-legacy",
        str(legacy_dir),
        kind="topic",
        pinned=False,
        base_db_path=env["db"],
    )

    resolved = resolver.resolve_space(
        cwd=str(env["default"]),
        conversation_id="conv-w1b-legacy",
        base_db_path=env["db"],
    )
    assert resolved["ok"]
    assert Path(resolved["space_path"]).resolve() == legacy_dir.resolve()
    assert not (legacy_dir / ".swarm").exists()

    listed = resolver.list_spaces(conversation_id="conv-w1b-legacy", base_db_path=env["db"])
    topic_paths = {Path(t["space_path"]).resolve() for t in listed["topics"]}
    assert legacy_dir.resolve() in topic_paths


# ── 2. Storage guard exempts own bound Topic Space (new + legacy), locks bus ─


def _open_space_swarm(env, *, scope_id: str, owner_sid: str, worker_sid: str, space_dir: Path):
    conn = env["conn"]
    bus.scope_open(
        conn,
        root_swarm_id=scope_id,
        owner_session=owner_sid,
        tier="B",
        vision_anchor={"goal": "Produce report in Topic Space"},
        scope_id=scope_id,
        loop_spec={
            "project_root": str(space_dir),
            "space_path": str(space_dir),
            "space_kind": "topic",
            "cwd": str(space_dir),
            "opt_in": True,
        },
    )
    bus.roster_upsert(
        conn,
        scope_id,
        worker_sid,
        role_name="writer",
        role_profile="coder",
        parent_session=owner_sid,
    )
    bus.step_create(
        conn,
        scope_id,
        name="writer-step",
        role_profile="coder",
        lane_key="writer",
        work_packet={
            "objective": "Write deliverables/report.md",
            "project_root": str(space_dir),
            "space_path": str(space_dir),
            "space_kind": "topic",
        },
    )
    bus.step_claim_cas(conn, scope_id, worker_sid, role_name="writer", lane_key="writer")
    return (scope_id, scope_id)


@pytest.mark.parametrize("layout_kind", ["new", "legacy"])
def test_storage_guard_allows_own_topic_space_and_blocks_bus_and_foreign_spaces(env, layout_kind):
    home = env["home"]
    if layout_kind == "new":
        own_space = home / "swarm-spaces" / "20261220-my-topic-a1b2c3"
        foreign_space = home / "swarm-spaces" / "20261220-my-topic-a1b2c3-other"
        env_rel = "swarm-spaces/20261220-my-topic-a1b2c3"
    else:
        own_space = home / "plugin-data" / "hermes-swarm" / "spaces" / "20261220-my-topic-a1b2c3"
        foreign_space = home / "plugin-data" / "hermes-swarm" / "spaces" / "20261220-other-999999"
        env_rel = "plugin-data/hermes-swarm/spaces/20261220-my-topic-a1b2c3"

    (own_space / "deliverables").mkdir(parents=True, exist_ok=True)
    (own_space / "deliverables" / "out.md").write_text("ok\n", encoding="utf-8")
    foreign_space.mkdir(parents=True, exist_ok=True)

    scope_id = f"sc-w1b-{layout_kind}"
    owner_sid = f"primary-{layout_kind}"
    worker_sid = f"worker-{layout_kind}"
    coords = _open_space_swarm(
        env,
        scope_id=scope_id,
        owner_sid=owner_sid,
        worker_sid=worker_sid,
        space_dir=own_space,
    )

    # _session_own_space_dirs returns own space and NEVER $HOME / $HERMES_HOME / swarm-bus
    own_dirs = storage_paths._session_own_space_dirs(coords, session_id=owner_sid)
    assert any(d == own_space.resolve() for d in own_dirs)
    assert Path.home().resolve() not in own_dirs
    assert home.resolve() not in own_dirs
    assert (home / "plugin-data" / "swarm-bus").resolve() not in own_dirs

    def _check(session_id: str, cmd: str) -> str | None:
        return storage_paths._swarm_storage_access_block_reason(
            "terminal",
            {"command": cmd},
            {"command": cmd},
            is_write_tool=False,
            is_shell=True,
            is_exec_code=False,
            session_id=session_id,
        )

    own_posix = own_space.as_posix()
    foreign_posix = foreign_space.as_posix()
    bus_posix = (home / "plugin-data" / "swarm-bus").as_posix()

    # Primary AND worker CAN ls / rg / cat / find inside their OWN Topic Space
    for sid in (owner_sid, worker_sid):
        assert _check(sid, f"ls -la {own_posix}") is None
        assert _check(sid, f"rg ok {own_posix}/deliverables") is None
        assert _check(sid, f"cat {own_posix}/deliverables/out.md") is None
        assert _check(sid, f"find {own_posix} -maxdepth 2") is None
        assert _check(sid, f"ls $HERMES_HOME/{env_rel}/deliverables") is None

        # Internal swarm-bus, DBs, audit.log, traversal, foreign spaces, and compound escapes stay BLOCKED!
        assert _check(sid, f"ls {bus_posix}") is not None
        assert _check(sid, f"cat {bus_posix}/swarm_bus.db") is not None
        assert _check(sid, f"cat {bus_posix}/audit.log") is not None
        assert _check(sid, f"ls {foreign_posix}") is not None
        assert _check(sid, f"ls {own_posix}/../../plugin-data/swarm-bus") is not None
        assert _check(sid, f"cat {own_posix}/swarm_bus.db") is not None
        assert _check(sid, f"ls {own_posix} && ls {bus_posix}") is not None


def test_session_own_space_dirs_never_returns_homeless_or_bus_roots(env):
    home = env["home"]
    conn = env["conn"]
    for idx, bad_path in enumerate(
        (
            Path.home(),
            home,
            home / "workspace",
            home / "plugin-data",
            home / "plugin-data" / "swarm-bus",
            home / "swarm-spaces",
            home / "plugin-data" / "hermes-swarm" / "spaces",
        )
    ):
        sid = f"sc-w1b-bad-{idx}"
        owner = f"own-bad-{idx}"
        bus.scope_open(
            conn,
            root_swarm_id=sid,
            owner_session=owner,
            tier="B",
            vision_anchor={"goal": "test"},
            scope_id=sid,
            loop_spec={"project_root": str(bad_path), "space_path": str(bad_path)},
        )
        got = storage_paths._session_own_space_dirs((sid, sid), session_id=owner)
        assert got == [], f"must refuse unsafe root {bad_path}, got {got}"


def test_bus_store_ref_regex_allows_swarm_spaces_and_blocks_store_or_traversal():
    assert guard_paths._BUS_STORE_REF_RE.search("/tmp/hh/swarm-spaces/20261220-topic-a1b2c3/notes.md") is None
    assert guard_paths._BUS_STORE_REF_RE.search("$HERMES_HOME/swarm-spaces/20261220-topic-a1b2c3/notes.md") is None
    assert guard_paths._BUS_STORE_REF_RE.search("${HERMES_HOME}/swarm-spaces/20261220-topic-a1b2c3") is None
    assert guard_paths._is_readonly_bus_name_search("rg step_submit $HERMES_HOME/swarm-spaces/20261220-topic-a1b2c3/notes.md")

    # Still blocks bare $HERMES_HOME, swarm-spaces root, traversal, and internal store paths
    assert guard_paths._BUS_STORE_REF_RE.search("$HERMES_HOME") is not None
    assert guard_paths._BUS_STORE_REF_RE.search("$HERMES_HOME/swarm-spaces") is not None
    assert guard_paths._BUS_STORE_REF_RE.search("$HERMES_HOME/swarm-spaces/20261220-topic-a1b2c3/../other") is not None
    assert guard_paths._BUS_STORE_REF_RE.search("$HERMES_HOME/plugin-data/swarm-bus") is not None
    assert guard_paths._BUS_STORE_REF_RE.search("$HERMES_HOME/swarm-spaces/20261220-topic-a1b2c3/swarm_bus.db") is not None
    assert not guard_paths._is_readonly_bus_name_search("rg step_submit $HERMES_HOME/swarm-spaces/20261220-topic-a1b2c3/../other")


# ── 3. effective_cwd for non-worktree Topic Space, RAM-ephemeral & $HOME guard


class _FakeLaunchReq:
    def __init__(self, **kwargs: Any) -> None:
        for k, v in kwargs.items():
            setattr(self, k, v)
        self.metadata = dict(kwargs.get("metadata") or {})


class _CaptureLifecycle:
    def __init__(self) -> None:
        self.requests: list[Any] = []

    def launch(self, req: Any) -> dict[str, Any]:
        self.requests.append(req)
        return {"subagent_id": f"sa-cap-{len(self.requests)}", "session_id": f"child-cap-{len(self.requests)}"}


class _CaptureCtx:
    def __init__(self, cwd: Path) -> None:
        self._cwd = str(cwd)
        self.subagent_lifecycle = _CaptureLifecycle()

    def session_cwd(self) -> str:
        return self._cwd

    def get_config(self, key: str, default=None):
        return default


def test_spawn_non_worktree_topic_space_sets_effective_cwd_and_ram_ephemeral_skips_disk_lease(env, monkeypatch):
    conn = env["conn"]
    space_dir = env["home"] / "swarm-spaces" / "20261220-research-a1b2c3"
    resolver.provision_space_dir(space_dir)

    scope_id = "sc-w1b-spawn-ts"
    bus.scope_open(
        conn,
        root_swarm_id=scope_id,
        owner_session="primary-ts",
        tier="B",
        vision_anchor={"goal": "Draft research brief"},
        scope_id=scope_id,
        loop_spec={
            "project_root": str(space_dir),
            "space_path": str(space_dir),
            "space_kind": "topic",
            "needs_coordinator": False,
            "launch_mode": "primary_direct",
            "opt_in": True,
        },
    )
    step_id = bus.step_create(
        conn,
        scope_id,
        name="researcher",
        role_profile="coder",
        lane_key="researcher",
        work_packet={"objective": "Write deliverables/brief.md"},
    )

    # First check spec_only mode (ctx=None) for launch_spec["cwd"] and RAM-ephemeral context
    spec_res = spawn_mod.spawn_step(None, conn, scope_id, step_id)
    assert spec_res["ok"], spec_res
    lspec = spec_res["launch_spec"]
    assert lspec.get("cwd") == str(space_dir)
    assert lspec.get("env", {}).get("SWARM_WORKSPACE_ROOT") == str(space_dir)
    assert "brain_lease_dir" not in spec_res
    assert "SWARM_LEASE_DIR" not in lspec.get("env", {})
    assert "Lease dir ($SWARM_LEASE_DIR):" not in lspec.get("context", "")
    assert "COMPASS.md, CHECKLIST.json, NOTES.md, raw_logs/" not in lspec.get("context", "")

    # Persisted packet also has cwd and workspace_root populated
    step_row = bus.step_get(conn, scope_id, step_id)
    pkt = json.loads(step_row["work_packet_json"])
    assert pkt.get("cwd") == str(space_dir)
    assert pkt.get("workspace_root") == str(space_dir)
    assert pkt.get("env", {}).get("SWARM_WORKSPACE_ROOT") == str(space_dir)

    # Also verify Path B SubagentLaunchRequest.metadata["cwd"]
    monkeypatch.setattr(spawn_mod, "SubagentLaunchRequest", _FakeLaunchReq)
    step_id2 = bus.step_create(
        conn,
        scope_id,
        name="editor",
        role_profile="coder",
        lane_key="editor",
        work_packet={"objective": "Polish deliverables/brief.md"},
    )
    ctx = _CaptureCtx(space_dir)
    launch_res = spawn_mod.spawn_step(ctx, conn, scope_id, step_id2)
    assert launch_res["ok"] and launch_res["launched"], launch_res
    assert len(ctx.subagent_lifecycle.requests) == 1
    req = ctx.subagent_lifecycle.requests[0]
    assert req.metadata.get("cwd") == str(space_dir)
    assert req.metadata.get("workspace_root") == str(space_dir)
    assert req.metadata.get("env", {}).get("SWARM_WORKSPACE_ROOT") == str(space_dir)


def test_spawn_refuses_home_as_effective_cwd(env):
    conn = env["conn"]
    home_dir = str(Path.home())
    scope_id = "sc-w1b-no-home"
    bus.scope_open(
        conn,
        root_swarm_id=scope_id,
        owner_session="primary-home",
        tier="B",
        vision_anchor={"goal": "Homeless check"},
        scope_id=scope_id,
        loop_spec={"project_root": home_dir, "opt_in": True},
    )
    step_id = bus.step_create(
        conn,
        scope_id,
        name="worker-h",
        role_profile="coder",
        lane_key="worker-h",
        work_packet={"objective": "Check cwd guard"},
    )
    res = spawn_mod.spawn_step(None, conn, scope_id, step_id)
    assert res["ok"], res
    lspec = res["launch_spec"]
    assert "cwd" not in lspec
    assert "SWARM_WORKSPACE_ROOT" not in lspec.get("env", {})


def test_shared_context_walk_tree_and_toolchain_refuse_home_and_homeless_roots(env):
    real_home = str(Path.home())
    assert shared_context._walk_tree(real_home) == []
    assert shared_context._walk_tree(str(env["home"])) == []
    assert shared_context._walk_tree(str(env["default"])) == []

    # Even if $HERMES_HOME/workspace contains a stray pyproject.toml, toolchain detection refuses it.
    (env["default"] / "pyproject.toml").write_text("[tool.pytest.ini_options]\n", encoding="utf-8")
    (env["default"] / "stray.py").write_text("x = 1\n", encoding="utf-8")
    tc_home = shared_context._detect_toolchain(real_home, [])
    assert tc_home["tools"] == [] and tc_home["configs"] == []
    tc_default = shared_context._detect_toolchain(str(env["default"]), [])
    assert tc_default["tools"] == [] and tc_default["configs"] == []

    pack = shared_context.build_shared_context_pack("sc-home-guard", real_home, use_cache=False)
    assert pack["tree"] == []
    assert pack["toolchain"]["tools"] == []

    # A real Topic Space walks normally!
    space_dir = env["home"] / "swarm-spaces" / "20261220-valid-a1b2c3"
    (space_dir / "deliverables").mkdir(parents=True, exist_ok=True)
    (space_dir / "deliverables" / "notes.md").write_text("# Notes\n", encoding="utf-8")
    assert shared_context._walk_tree(str(space_dir)) == ["deliverables/notes.md"]


# ── 4. Middleware terminal workdir defaulting & cold-session IaC short-circuit


def test_middleware_defaults_terminal_workdir_for_topic_space_and_skips_iac_on_cold_chat(env, monkeypatch):
    space_dir = env["home"] / "swarm-spaces" / "20261220-mw-topic-a1b2c3"
    resolver.provision_space_dir(space_dir)
    _open_space_swarm(
        env,
        scope_id="sc-w1b-mw",
        owner_sid="primary-mw",
        worker_sid="worker-mw",
        space_dir=space_dir,
    )

    # Worker omitting workdir gets defaulted to the Topic Space path
    res = mw.on_tool_request(
        tool_name="terminal",
        args={"command": "pwd"},
        session_id="worker-mw",
    )
    assert isinstance(res, dict), res
    assert res["args"]["workdir"] == str(space_dir)
    assert res["args"]["command"] == "pwd"
    trace = mw.get_middleware_trace("worker-mw")
    assert trace and any(e.get("name") == "default_workdir" for e in trace[-1]["entries"])

    # Explicit workdir is preserved untouched
    explicit_dir = str(space_dir / "deliverables")
    res_explicit = mw.on_tool_request(
        tool_name="terminal",
        args={"command": "pwd", "workdir": explicit_dir},
        session_id="worker-mw",
    )
    assert res_explicit is None

    # Cold non-swarm chat short-circuits ABOVE _iac_guard.classify_command (zero calls!)
    iac_calls: list[str] = []

    class _SpyGuard:
        def classify_command(self, cmd: str) -> dict[str, Any]:
            iac_calls.append(cmd)
            return {"decision": "outbox"}

    monkeypatch.setattr(mw, "_iac_guard_module", lambda: _SpyGuard())
    cold_res = mw.on_tool_request(
        tool_name="terminal",
        args={"command": "terraform apply -auto-approve"},
        session_id="cold-non-swarm-session",
    )
    assert cold_res is None
    assert iac_calls == [], f"cold non-swarm chat must not call IaC classifier, saw: {iac_calls}"

    # Active swarm session STILL runs IaC classification!
    _ = mw.on_tool_request(
        tool_name="terminal",
        args={"command": "terraform apply -auto-approve"},
        session_id="worker-mw",
    )
    assert len(iac_calls) >= 1 and all(c == "terraform apply -auto-approve" for c in iac_calls)
