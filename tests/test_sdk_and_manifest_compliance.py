"""Track M1: 100% hermes_sdk purity, manifest lockstep, commands, and standalone REST dashboard."""

from __future__ import annotations

import ast
import importlib.util
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient
from hermes_sdk import CommandContext, HookContext, Plugin
from hermes_sdk.hooks import TurnInput
from hermes_sdk.testing import FakeServices, TestHost

from hermes_swarm import plugin, swarm_commands, swarm_config, swarm_hooks, swarm_store

REPO_ROOT = Path(__file__).resolve().parents[1]
SEMVER_LITERAL_RE = re.compile(r"^\d+\.\d+\.\d+$")


def _load_standalone_dashboard_module():
    api_path = REPO_ROOT / "dashboard" / "plugin_api.py"
    spec = importlib.util.spec_from_file_location("test_swarm_dashboard_api", str(api_path))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_plugin_exports_sdk_plugin_without_legacy_register() -> None:
    assert isinstance(plugin, Plugin)
    init_tree = ast.parse((REPO_ROOT / "__init__.py").read_text(encoding="utf-8"))
    top_defs = {
        node.name
        for node in init_tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    assert "register" not in top_defs
    assert plugin.initializer is not None


def test_manifest_matches_sdk_declarations_1_to_1() -> None:
    manifest = yaml.safe_load((REPO_ROOT / "plugin.yaml").read_text(encoding="utf-8"))
    assert manifest["name"] == "hermes-swarm"
    assert manifest["manifest_version"] == 2
    assert manifest["api_version"] == 1
    assert manifest["version"] == swarm_config.read_plugin_version(REPO_ROOT)
    assert re.fullmatch(r"\d+\.\d+\.\d+", manifest["version"])
    assert manifest["requires_hermes"] == ">=1.1.0,<2.0.0"

    declared = plugin.declarations()
    expected_tools = [
        "swarm_control",
        "swarm_dispatch",
        "swarm_integrate",
        "swarm_plan",
        "swarm_status",
        "swarm_submit",
    ]
    assert declared["provides_tools"] == expected_tools
    assert sorted(manifest["provides_tools"]) == expected_tools
    assert sorted(manifest["provides_hooks"]) == declared["provides_hooks"]
    assert declared["provides_middleware"] == []
    assert "provides_middleware" not in manifest
    assert "provides_locales" not in manifest
    assert "capabilities" not in manifest

    expected_config_keys = {
        "workspace_mode",
        "role_routes",
        "fallback_to_default_route",
        "max_swarm_depth",
        "max_total_packets_per_run",
        "packet_timeout_s",
        "max_stored_runs",
    }
    assert set(manifest["config_schema"].keys()) == expected_config_keys


def test_pyproject_and_dynamic_version_lockstep() -> None:
    pyproject_text = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    canonical_version = swarm_config.read_plugin_version(REPO_ROOT)
    assert f'version = "{canonical_version}"' in pyproject_text
    assert 'requires-python = ">=3.11,<4.0"' in pyproject_text
    assert "dependencies = []" in pyproject_text
    assert re.fullmatch(r"\d+\.\d+\.\d+", canonical_version)

    # No runtime .py file may hardcode a bare X.Y.Z semver literal (bump_version.py AST gate).
    runtime_files = [
        p
        for p in sorted(REPO_ROOT.glob("*.py")) + sorted((REPO_ROOT / "dashboard").glob("*.py"))
        if p.name != "conftest.py"
    ]
    offenders: list[str] = []
    for path in runtime_files:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                if SEMVER_LITERAL_RE.match(node.value.strip()):
                    offenders.append(f"{path.name}:{node.lineno}={node.value!r}")
    assert offenders == []


def test_skill_has_valid_frontmatter_and_no_body_horizontal_rules() -> None:
    skill_path = REPO_ROOT / "skills" / "swarm" / "SKILL.md"
    text = skill_path.read_text(encoding="utf-8")
    assert text.startswith("---\n")
    parts = text.split("---\n", 2)
    assert len(parts) == 3
    frontmatter = yaml.safe_load(parts[1])
    assert frontmatter["name"] == "swarm"
    assert frontmatter["version"] == swarm_config.read_plugin_version(REPO_ROOT)
    body = parts[2]
    assert not any(line.strip() == "---" for line in body.splitlines())


def test_five_slash_commands_end_to_end(tmp_path: Path) -> None:
    services = FakeServices(session_id="sess-cmd-1", cwd=tmp_path)
    with TestHost(plugin, services=services) as host:
        ready_msg = host.run_command("swarm", "")
        assert isinstance(ready_msg, str) and "Concurrency ceiling (M):" in ready_msg

        armed_msg = host.run_command("swarm", "Build modular parser and tests")
        assert isinstance(armed_msg, str) and "Swarm armed for goal:" in armed_msg

        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Build modular parser and tests",
                "workspace_root": str(tmp_path),
                "packets": [{"worker_id": "w1", "role": "coder", "goal": "Implement parser"}],
            },
        )
        assert isinstance(plan, dict) and plan["ok"] is True

        status_text = host.run_command("swarm-status", "")
        assert isinstance(status_text, str) and plan["run_id"] in status_text

        paused_text = host.run_command("swarm-pause", "manual review")
        assert isinstance(paused_text, str) and "paused" in paused_text

        resumed_text = host.run_command("swarm-resume", "")
        assert isinstance(resumed_text, str) and "resumed" in resumed_text

        stopped_text = host.run_command("swarm-stop", "complete")
        assert isinstance(stopped_text, str) and "stopped" in stopped_text

        cannot_resume = host.run_command("swarm-resume", "")
        assert isinstance(cannot_resume, str) and "cannot be resumed" in cannot_resume


def test_cmd_swarm_auto_injects_turn_when_host_accepts(tmp_path: Path) -> None:
    services = FakeServices(session_id="sess-cmd-auto", cwd=tmp_path)
    long_goal = "Build modular parser and tests " + ("x" * 260)
    with TestHost(plugin, services=services) as host:
        armed_msg = host.run_command("swarm", long_goal)
        assert isinstance(armed_msg, str) and "Swarm armed for goal:" in armed_msg
        assert "starting now" in armed_msg.lower()
        assert "..." in armed_msg
        assert services.session.injected == [long_goal]
        store = swarm_store.get_store(services)
        assert store.get_armed_goal("sess-cmd-auto") == long_goal


def test_cmd_swarm_falls_back_cleanly_when_injection_denied(tmp_path: Path) -> None:
    services = FakeServices(session_id="sess-cmd-deny", cwd=tmp_path)
    goal = "Refactor parser pipeline"
    try:
        denied_ctx = CommandContext(
            session_id="sess-cmd-deny",
            session_key="agent:main:local:dm:sess-cmd-deny",
            platform="local",
            source="desktop",
            _services=services,
            _session=SimpleNamespace(inject=lambda _text: False),
        )
        reply_denied = swarm_commands.cmd_swarm(denied_ctx, goal)
        assert "Swarm armed for goal:" in reply_denied
        assert "go" in reply_denied.lower()
        assert "plugins.entries.hermes-swarm.allow_gateway_injection true" in reply_denied
        assert "/hermes-swarm:swarm <goal>" in reply_denied
        store = swarm_store.get_store(services)
        assert store.get_armed_goal("sess-cmd-deny") == goal

        no_session_ctx = CommandContext(
            session_id="sess-cmd-nosess",
            session_key="",
            platform="cli",
            source="cli",
            _services=services,
            _session=None,
        )
        reply_nosess = swarm_commands.cmd_swarm(no_session_ctx, goal)
        assert "Swarm armed for goal:" in reply_nosess
        assert "allow_gateway_injection true" in reply_nosess
        assert store.get_armed_goal("sess-cmd-nosess") == goal
    finally:
        swarm_store.release_store(services.data_dir)


def test_swarm_dispatch_emits_absolute_write_and_tool_call_guidance(tmp_path: Path) -> None:
    services = FakeServices(session_id="sess-dispatch-guidance", cwd=tmp_path)
    with TestHost(plugin, services=services) as host:
        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Implement parser module",
                "workspace_root": str(tmp_path),
                "workspace_mode": "isolated_copy",
                "packets": [
                    {
                        "worker_id": "w1",
                        "role": "coder",
                        "goal": "Write parser.py",
                        "owned_paths": ["parser.py"],
                    }
                ],
            },
        )
        assert plan["ok"] is True
        disp = host.call_tool("swarm_dispatch", {"run_id": plan["run_id"]})
        assert disp["ok"] is True
        ctx_text = disp["delegate_task_payload"]["tasks"][0]["context"]
        assert "Write Policy: Always pass absolute paths inside" in ctx_text
        assert "tool_describe(['swarm_submit'])" in ctx_text


def test_armed_turn_injects_tool_describe_guidance_and_session_key_fallback(tmp_path: Path) -> None:
    services = FakeServices(session_id="sess-key-fallback", cwd=tmp_path)
    try:
        store = swarm_store.get_store(services)
        store.arm_session("agent:main:local:dm:cold-chat", "Build CLI tool")
        hctx = HookContext(
            plugin_id="hermes-swarm",
            _services=services,
            _session=SimpleNamespace(session_id="", key="agent:main:local:dm:cold-chat"),
        )
        event = TurnInput(
            session_id="",
            user_message="go",
            conversation_history=[],
            is_first_turn=True,
        )
        added = swarm_hooks.on_turn_before_start(hctx, event)
        assert added is not None
        assert "Build CLI tool" in added.text
        assert "tool_describe" in added.text
        assert "tool_call" in added.text

        # Also confirm cmd_swarm uses session_key when session_id is empty.
        cctx = CommandContext(
            session_id="",
            session_key="agent:main:local:dm:cold-cmd",
            platform="local",
            source="desktop",
            _services=services,
            _session=SimpleNamespace(inject=lambda _text: True, key="agent:main:local:dm:cold-cmd"),
        )
        swarm_commands.cmd_swarm(cctx, "Build second tool")
        assert store.get_armed_goal("agent:main:local:dm:cold-cmd") == "Build second tool"
        assert store.get_armed_goal("") is None
    finally:
        swarm_store.release_store(services.data_dir)


def test_dashboard_api_standalone_host_ready_and_rest_routes(tmp_path: Path) -> None:
    api_path = REPO_ROOT / "dashboard" / "plugin_api.py"
    api_src = api_path.read_text(encoding="utf-8")
    # Strict plugins.isolation: host check — zero streaming markers anywhere in dashboard/*.py.
    for marker in ("StreamingResponse", "EventSourceResponse", ".websocket(", "WebSocket"):
        assert marker not in api_src

    # Verify zero other plugin .py files import dashboard.plugin_api.
    for py_file in REPO_ROOT.glob("*.py"):
        if py_file.name == "conftest.py":
            continue
        assert "dashboard.plugin_api" not in py_file.read_text(encoding="utf-8")

    dash_mod = _load_standalone_dashboard_module()
    assert hasattr(dash_mod, "dashboard_backend")
    assert not hasattr(dash_mod, "router")

    fake_data_dir = tmp_path / "plugin-data"
    fake_data_dir.mkdir(parents=True, exist_ok=True)
    fake_dash_services = SimpleNamespace(
        plugin_id="hermes-swarm",
        services=SimpleNamespace(data_dir=fake_data_dir),
    )

    app = FastAPI()
    app.include_router(
        dash_mod.dashboard_backend.build_router(fake_dash_services),
        prefix="/api/plugins/hermes-swarm",
    )
    client = TestClient(app)

    # Fresh empty state (before DB exists) returns 200 valid JSON schema.
    resp = client.get("/api/plugins/hermes-swarm/state")
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["run"] is None
    assert set(body.keys()) >= {"run", "scaling", "workspace", "workers", "telemetry", "circuit_breaker"}

    # Seed a real run into swarm.db and verify /state, /runs, and /control.
    store = swarm_store.SwarmStore(fake_data_dir / "swarm.db")
    rid = store.create_run(
        session_id="sess-rest",
        goal="Verify dashboard REST",
        workspace_mode="non_git_workspace",
        effective_workspace_mode="shared_scoped",
        configured_workspace_mode="auto",
        project_root=str(tmp_path),
        is_git_repo=False,
        max_concurrent_children=10,
        concurrency_source="hermes_default",
        scaling_mode="flat",
        tier_count=1,
        lead_count=0,
        workers_per_lead=0,
        depth=0,
        max_swarm_depth=2,
        max_total_packets=64,
        packet_timeout_s=600,
        prefix_sha256="abc123",
        budget_directive="directive",
    )
    store.add_packets(rid, [{"worker_id": "w1", "role": "coder", "goal": "Write module"}])

    state_resp = client.get(f"/api/plugins/hermes-swarm/state?run_id={rid}")
    assert state_resp.status_code == 200
    data = state_resp.json()
    assert data["run"]["run_id"] == rid
    assert data["scaling"]["mode"] == "flat"
    assert data["workspace"]["mode"] == "non_git_workspace"
    assert len(data["workers"]) == 1

    runs_resp = client.get("/api/plugins/hermes-swarm/runs")
    assert runs_resp.status_code == 200
    assert runs_resp.json()["count"] == 1

    ctrl_resp = client.post("/api/plugins/hermes-swarm/control", json={"action": "pause", "run_id": rid})
    assert ctrl_resp.status_code == 200
    assert ctrl_resp.json()["run"]["status"] == "paused"

    bad_ctrl = client.post("/api/plugins/hermes-swarm/control", json={"action": "unknown_op", "run_id": rid})
    assert bad_ctrl.status_code == 400

    # Strict session scoping: foreign session_id sees empty state, not sess-rest's run.
    foreign = client.get("/api/plugins/hermes-swarm/state?session_id=other-sess")
    assert foreign.status_code == 200
    assert foreign.json()["run"] is None

    # Desktop API contract: supports BOTH ?session= AND ?session_id=, never leaks across sessions,
    # emits run.id, run.total_packets, workspace.conflict_count, nested worker.route dict + flat fields,
    # and preserves adaptive_concurrency=0 on billing breaker.
    by_session = client.get("/api/plugins/hermes-swarm/state?session=sess-rest")
    assert by_session.status_code == 200
    sdata = by_session.json()
    assert sdata["run"]["id"] == rid
    assert sdata["run"]["run_id"] == rid
    assert sdata["run"]["total_packets"] == 1
    assert sdata["run"]["packet_count"] == 1
    assert sdata["workspace"]["conflict_count"] == 0
    assert sdata["workspace"]["conflicts"] == []

    idle_session = client.get("/api/plugins/hermes-swarm/state?session=idle-chat-xyz")
    assert idle_session.status_code == 200
    assert idle_session.json()["run"] is None
    assert idle_session.json()["workspace"]["conflict_count"] == 0

    # Update packet telemetry + run conflicts + 402 breaker (adaptive_concurrency=0) and verify API shape.
    pkts = store.list_packets(rid)
    store.update_packet(
        pkts[0]["packet_id"],
        route_label="fast",
        route_backend="model_map",
        model="demo/model",
        provider="openrouter",
        fallback_activated=True,
        refused=True,
    )
    store.update_run_status(
        rid,
        "paused",
        conflicts=[{"worker_id": "w1", "summary": "conflict"}],
        scope_healthy=False,
    )
    store.save_circuit_breaker(
        rid,
        {
            "tripped": True,
            "category": "billing_or_auth",
            "reason": "HTTP 402 credit exhausted",
            "retry_after_s": 0.0,
            "retry_after_until": 0.0,
            "adaptive_concurrency": 0,
            "consecutive_failures": 1,
            "consecutive_successes": 0,
        },
    )
    rich = client.get(f"/api/plugins/hermes-swarm/state?run_id={rid}").json()
    assert rich["workspace"]["conflict_count"] == 1
    assert len(rich["workspace"]["conflicts"]) == 1
    assert rich["workspace"]["scope_healthy"] is False
    w0 = rich["workers"][0]
    assert isinstance(w0["route"], dict)
    assert w0["route"]["name"] == "fast"
    assert w0["route"]["label"] == "fast"
    assert w0["route"]["backend"] == "model_map"
    assert w0["route"]["model"] == "demo/model"
    assert w0["route"]["provider"] == "openrouter"
    assert w0["route"]["fallback_activated"] is True
    assert w0["route"]["refused"] is True
    assert w0["backend"] == "model_map"
    assert w0["fallback_activated"] is True
    assert w0["refused"] is True
    assert rich["circuit_breaker"]["adaptive_concurrency"] == 0

    # Control reset_breaker restores concurrency and clears tripped state.
    reset_resp = client.post(
        "/api/plugins/hermes-swarm/control",
        json={"action": "reset_breaker", "session": "sess-rest"},
    )
    assert reset_resp.status_code == 200
    assert reset_resp.json()["circuit_breaker"]["tripped"] is False
    assert reset_resp.json()["circuit_breaker"]["adaptive_concurrency"] == 10


def test_session_lifecycle_hooks_reset_delete_and_interrupt(tmp_path: Path) -> None:
    from hermes_sdk.hooks import session, turn

    services = FakeServices(session_id="sess-life", cwd=tmp_path)
    with TestHost(plugin, services=services) as host:
        host.run_command("swarm", "Initial armed goal")
        host.fire_hook(
            session.reset,
            {"session_id": "sess-life", "old_session_id": "sess-life", "new_session_id": "sess-life-2"},
        )
        # Armed goal cleared after /new reset -> turn.before_start stays silent.
        assert host.fire_hook(
            turn.before_start,
            {
                "session_id": "sess-life",
                "user_message": "hi",
                "conversation_history": [],
                "is_first_turn": True,
            },
        ) == [None]

        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Lifecycle run",
                "workspace_root": str(tmp_path),
                "packets": [{"worker_id": "w1", "goal": "Work"}],
            },
        )
        rid = plan["run_id"]
        host.call_tool("swarm_dispatch", {"run_id": rid, "provision_workspaces": False})

        # Interruption pauses running run cleanly.
        host.fire_hook(
            turn.interrupted,
            {
                "session_key": "sess-life",
                "platform": "cli",
                "reason": "user_stop",
                "invalidation_reason": "stop",
            },
        )
        assert host.call_tool("swarm_status", {"run_id": rid})["run"]["status"] == "paused"

        # Session deletion (including deleted_ids) archives active/paused runs.
        host.fire_hook(
            session.deleted,
            {"session_id": "parent-other", "reason": "deleted", "deleted_ids": ["sess-life"]},
        )
        assert host.call_tool("swarm_status", {"run_id": rid})["run"]["status"] == "archived"
