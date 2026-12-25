"""Track M4: Official advanced-delegation v1.3.0 interop, refusal handling, and telemetry attribution."""

from __future__ import annotations

import json
from pathlib import Path

from hermes_sdk import BackendInfo
from hermes_sdk.hooks import model, subagent, tool
from hermes_sdk.testing import FakeServices, TestHost

from hermes_swarm import plugin, swarm_delegation


class _FakeDelegationBackends:
    def __init__(self, selected: str, backends: tuple[BackendInfo, ...]) -> None:
        self._selected = selected
        self._backends = backends

    def list(self, family: str) -> tuple[BackendInfo, ...]:
        assert family == "delegation"
        return self._backends

    def selected(self, family: str) -> str:
        assert family == "delegation"
        return self._selected

    def section(self, family: str):
        return {"backend": self._selected}

    def config(self, name: str, *, family: str = "delegation"):
        raise ValueError("not owned")


def test_no_competing_delegation_provider_registered() -> None:
    assert plugin.providers == ()
    assert plugin.provider_factories == ()


def test_role_routes_map_to_option_for_model_map_and_profile_for_profile_routes(tmp_path: Path) -> None:
    backends_model_map = _FakeDelegationBackends(
        "model_map",
        (
            BackendInfo(name="default", label="Default", summary="Built-in"),
            BackendInfo(name="model_map", label="Model Map", summary="Named routes", available=True),
        ),
    )
    svc_mm = FakeServices(
        session_id="sess-mm",
        cwd=tmp_path,
        backends=backends_model_map,
        settings={"role_routes": {"coder": "fast", "reviewer": "deep"}},
    )
    with TestHost(plugin, services=svc_mm) as host:
        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Routed model_map run",
                "workspace_root": str(tmp_path),
                "packets": [
                    {"worker_id": "w1", "role": "coder", "goal": "Write code", "owned_paths": ["a.py"]},
                    {"worker_id": "w2", "role": "reviewer", "goal": "Review code", "owned_paths": ["b.py"]},
                ],
            },
        )
        disp = host.call_tool(
            "swarm_dispatch",
            {"run_id": plan["run_id"], "provision_workspaces": False},
        )
        tasks = disp["delegate_task_payload"]["tasks"]
        assert tasks[0]["option"] == "fast"
        assert tasks[1]["option"] == "deep"
        assert "route" not in tasks[0]
        assert "profile" not in tasks[0]

    # profile_routes maps role_routes -> per-task "profile"
    backends_pr = _FakeDelegationBackends(
        "profile_routes",
        (
            BackendInfo(name="default", label="Default", summary="Built-in"),
            BackendInfo(name="profile_routes", label="Profiles", summary="Hermes profiles", available=True),
        ),
    )
    svc_pr = FakeServices(
        session_id="sess-pr",
        cwd=tmp_path,
        backends=backends_pr,
        settings={"role_routes": {"coder": "eng-profile"}},
    )
    with TestHost(plugin, services=svc_pr) as host:
        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Routed profile_routes run",
                "workspace_root": str(tmp_path),
                "packets": [{"worker_id": "w1", "role": "coder", "goal": "Write code"}],
            },
        )
        disp = host.call_tool(
            "swarm_dispatch",
            {"run_id": plan["run_id"], "provision_workspaces": False},
        )
        tasks = disp["delegate_task_payload"]["tasks"]
        assert tasks[0]["profile"] == "eng-profile"
        assert "option" not in tasks[0]
        assert "route" not in tasks[0]

    # Standalone (default backend) omits both option and profile cleanly.
    backends_def = _FakeDelegationBackends(
        "default",
        (BackendInfo(name="default", label="Default", summary="Built-in"),),
    )
    svc_def = FakeServices(
        session_id="sess-def",
        cwd=tmp_path,
        backends=backends_def,
        settings={"role_routes": {"coder": "fast"}},
    )
    with TestHost(plugin, services=svc_def) as host:
        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Standalone run",
                "workspace_root": str(tmp_path),
                "packets": [{"worker_id": "w1", "role": "coder", "goal": "Write code"}],
            },
        )
        disp = host.call_tool(
            "swarm_dispatch",
            {"run_id": plan["run_id"], "provision_workspaces": False},
        )
        tasks = disp["delegate_task_payload"]["tasks"]
        assert "option" not in tasks[0]
        assert "profile" not in tasks[0]
        assert "route" not in tasks[0]


def test_partial_batch_refusal_fallback_vs_actionable_error() -> None:
    original_tasks = [
        {"goal": "Task zero goal", "option": "fast", "key": "p1"},
        {"goal": "Task one goal", "option": "missing-opt", "key": "p2"},
    ]
    # Upstream background mode shape with refused[] array
    bg_result = {
        "status": "dispatched",
        "mode": "background",
        "count": 1,
        "subagent_ids": ["sub-001"],
        "refused": [
            {
                "task_index": 1,
                "status": "error",
                "summary": None,
                "error": "Task 1: 'option' must be one of fast, deep (got 'missing-opt').",
                "api_calls": 0,
                "duration_seconds": 0,
                "route": {"backend": "model_map", "refused": True},
                "key": "p2",
            }
        ],
    }
    outcome = swarm_delegation.parse_delegate_tool_result(bg_result)
    assert outcome.mode == "background"
    assert outcome.has_refusals is True
    assert len(outcome.refused) == 1
    assert outcome.refused[0].task_index == 1

    # fallback_to_default_route=True strips option/profile for refused task only
    retry_res = swarm_delegation.handle_partial_batch_refusals(
        original_tasks, outcome, fallback_to_default_route=True
    )
    assert retry_res.action == "retry_default_route"
    assert retry_res.refused_indices == (1,)
    assert len(retry_res.retry_tasks) == 1
    assert retry_res.retry_tasks[0]["goal"] == "Task one goal"
    assert "option" not in retry_res.retry_tasks[0]

    # fallback_to_default_route=False returns actionable error
    err_res = swarm_delegation.handle_partial_batch_refusals(
        original_tasks, outcome, fallback_to_default_route=False
    )
    assert err_res.action == "error"
    assert "missing-opt" in err_res.message
    assert "fallback_to_default_route" in err_res.message


def test_hooks_extract_route_model_provider_and_cache_telemetry(tmp_path: Path) -> None:
    services = FakeServices(session_id="sess-obs", cwd=tmp_path)
    with TestHost(plugin, services=services) as host:
        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Observe delegation telemetry",
                "workspace_root": str(tmp_path),
                "packets": [{"worker_id": "w1", "role": "coder", "goal": "Implement feature"}],
            },
        )
        rid = plan["run_id"]
        pid = plan["packet_ids"][0]
        host.call_tool("swarm_dispatch", {"run_id": rid, "provision_workspaces": False})

        # 1. Subagent starts
        host.fire_hook(
            subagent.started,
            {
                "parent_session_id": "sess-obs",
                "child_session_id": "child-obs-1",
                "child_subagent_id": "sub-obs-1",
                "child_role": "coder",
                "child_goal": "Implement feature",
            },
        )
        # 2. ApiReceived in child session populates model, provider, tokens, cache hit %
        host.fire_hook(
            model.request.finished,
            {
                "session_id": "child-obs-1",
                "provider": "openrouter",
                "model": "example/fast-model",
                "response_model": "example/fast-model",
                "api_call_count": 1,
                "started_at": 100.0,
                "ended_at": 102.0,
                "api_duration": 2.0,
                "message_count": 4,
                "usage": {
                    "prompt_tokens": 1000,
                    "cache_read_tokens": 750,
                    "completion_tokens": 200,
                },
                "assistant_message": {"role": "assistant", "content": "done"},
                "assistant_content_chars": 4,
                "assistant_tool_call_count": 0,
            },
        )
        # 3. delegate_task ToolFinished reports route.backend, route.label, fallback_activated
        delegate_result = json.dumps(
            {
                "results": [
                    {
                        "task_index": 0,
                        "key": pid,
                        "status": "completed",
                        "duration_seconds": 3.5,
                        "model": "example/fast-model",
                        "route": {
                            "backend": "model_map",
                            "label": "fast",
                            "provider": "openrouter",
                            "model": "example/fast-model",
                            "fallback_activated": True,
                        },
                    }
                ]
            }
        )
        host.fire_hook(
            tool.finished,
            {
                "session_id": "sess-obs",
                "tool_name": "delegate_task",
                "args": {"tasks": [{"goal": "Implement feature"}]},
                "result": delegate_result,
            },
        )
        # 4. Subagent stops
        host.fire_hook(
            subagent.stopped,
            {
                "parent_session_id": "sess-obs",
                "child_session_id": "child-obs-1",
                "child_role": "coder",
                "child_status": "completed",
                "tool_call_history": [],
                "duration_ms": 3500,
            },
        )

        status = host.call_tool("swarm_status", {"run_id": rid})
        assert status["workers"][0]["route"] == "fast"
        assert status["workers"][0]["backend"] == "model_map"
        assert status["workers"][0]["model"] == "example/fast-model"
        assert status["workers"][0]["provider"] == "openrouter"
        assert status["workers"][0]["fallback_activated"] is True
        assert status["telemetry"]["cache_hit_pct"] == 75.0


def test_wave2_refusal_targets_active_wave_and_wires_fallback_to_default_route(
    tmp_path: Path,
) -> None:
    from hermes_sdk.hooks import turn

    backends_mm = _FakeDelegationBackends(
        "model_map",
        (
            BackendInfo(name="default", label="Default", summary="Built-in"),
            BackendInfo(name="model_map", label="Model Map", summary="Named routes", available=True),
        ),
    )

    # Case 1: fallback_to_default_route=True — Wave 2 task_index=0 refusal (no key) must NOT touch completed Wave 1 w1.
    svc_fb = FakeServices(
        session_id="sess-w2-fb",
        cwd=tmp_path,
        backends=backends_mm,
        settings={"role_routes": {"coder": "missing-opt"}, "fallback_to_default_route": True},
    )
    with TestHost(plugin, services=svc_fb) as host:
        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Multi-wave refusal handling",
                "workspace_root": str(tmp_path),
                "packets": [
                    {"worker_id": "w1", "role": "coder", "goal": "Wave 1 task", "owned_paths": ["a.py"]},
                    {"worker_id": "w2", "role": "coder", "goal": "Wave 2 task", "owned_paths": ["b.py"]},
                ],
            },
        )
        rid = plan["run_id"]
        host.call_tool("swarm_dispatch", {"run_id": rid, "packet_ids": ["w1"], "provision_workspaces": False})
        host.call_tool(
            "swarm_submit",
            {"run_id": rid, "worker_id": "w1", "status": "completed", "summary": "Wave 1 done"},
        )

        # Dispatch Wave 2 (w2) and simulate refusal with task_index=0 and NO key.
        disp2 = host.call_tool(
            "swarm_dispatch", {"run_id": rid, "packet_ids": ["w2"], "provision_workspaces": False}
        )
        assert disp2["delegate_task_payload"]["tasks"][0]["option"] == "missing-opt"

        refusal_result = json.dumps(
            {
                "status": "dispatched",
                "mode": "background",
                "subagent_ids": [],
                "refused": [
                    {
                        "task_index": 0,
                        "status": "error",
                        "error": "unknown option 'missing-opt'",
                        "route": {"backend": "model_map", "refused": True},
                    }
                ],
            }
        )
        host.fire_hook(
            tool.finished,
            {
                "session_id": "sess-w2-fb",
                "tool_name": "delegate_task",
                "args": {"tasks": disp2["delegate_task_payload"]["tasks"]},
                "result": refusal_result,
            },
        )

        status = host.call_tool("swarm_status", {"run_id": rid})
        by_id = {w["id"]: w for w in status["workers"]}
        assert by_id["w1"]["status"] == "completed"
        assert by_id["w1"]["refused"] is False
        assert by_id["w2"]["status"] == "refused"
        assert by_id["w2"]["refused"] is True
        assert by_id["w2"]["fallback_activated"] is True
        assert status["refusal_resolution"]["action"] == "retry_default_route"
        assert "option" not in status["refusal_resolution"]["retry_tasks"][0]

        # turn.before_start surfaces refusal retry guidance at user-message tail.
        tail = host.fire_hook(
            turn.before_start,
            {
                "session_id": "sess-w2-fb",
                "user_message": "Retry refused packet",
                "conversation_history": [],
                "is_first_turn": False,
            },
        )
        assert tail and "DELEGATION_REFUSAL action=retry_default_route" in tail[0]["context"]

        # Re-dispatching the refused fallback packet strips 'option' for default route retry.
        retry_disp = host.call_tool(
            "swarm_dispatch", {"run_id": rid, "packet_ids": ["w2"], "provision_workspaces": False}
        )
        assert "option" not in retry_disp["delegate_task_payload"]["tasks"][0]

    # Case 2: fallback_to_default_route=False surfaces actionable error guidance without fallback flag.
    svc_strict = FakeServices(
        session_id="sess-w2-strict",
        cwd=tmp_path,
        backends=backends_mm,
        settings={"role_routes": {"coder": "missing-opt"}, "fallback_to_default_route": False},
    )
    with TestHost(plugin, services=svc_strict) as host:
        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Strict refusal error",
                "workspace_root": str(tmp_path),
                "packets": [{"worker_id": "w1", "role": "coder", "goal": "Task 1"}],
            },
        )
        rid = plan["run_id"]
        disp = host.call_tool("swarm_dispatch", {"run_id": rid, "provision_workspaces": False})
        host.fire_hook(
            tool.finished,
            {
                "session_id": "sess-w2-strict",
                "tool_name": "delegate_task",
                "args": {"tasks": disp["delegate_task_payload"]["tasks"]},
                "result": json.dumps({"error": "all tasks refused"}),
            },
        )
        status = host.call_tool("swarm_status", {"run_id": rid})
        assert status["workers"][0]["status"] == "refused"
        assert status["workers"][0]["fallback_activated"] is False
        assert status["refusal_resolution"]["action"] == "error"
        assert "fallback_to_default_route=false" in status["refusal_resolution"]["message"]
