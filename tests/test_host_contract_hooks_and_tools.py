"""Red-Before-Green v1.0.5 host-contract, hooks, and tools hardening oracle suite."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from hermes_sdk import BackendInfo, ToolError
from hermes_sdk.hooks import model, subagent, tool
from hermes_sdk.testing import FakeServices, TestHost

from hermes_swarm import (
    plugin,
    swarm_config,
    swarm_delegation,
    swarm_hooks,
    swarm_resilience,
    swarm_store,
    swarm_tools,
    swarm_workspace,
)

# Verified verbatim from Hermes agent/delegation_provider.py.
PINNED_RESERVED_TASK_PARAMETERS: frozenset[str] = frozenset(
    {
        "goal",
        "context",
        "index",
        "output_schema",
        "images",
        "group",
        "role",
        "toolsets",
        "acp_command",
        "acp_args",
        "provider",
        "model",
        "base_url",
        "api_key",
        "api_mode",
    }
)


class _StrictBackends:
    def __init__(
        self,
        selected: str = "default",
        backends: tuple[BackendInfo, ...] = (),
        section_data: dict[str, Any] | None = None,
    ) -> None:
        self._selected = selected
        self._backends = backends
        self._section_data = section_data or {}
        self.config_called = False

    def list(self, family: str) -> tuple[BackendInfo, ...]:
        assert family == "delegation"
        return self._backends

    def selected(self, family: str) -> str:
        assert family == "delegation"
        return self._selected

    def section(self, family: str) -> dict[str, Any]:
        assert family == "delegation"
        return dict(self._section_data)

    def config(self, name: str, *, family: str = "delegation") -> dict[str, Any]:
        self.config_called = True
        raise AssertionError(f"backends.config({name!r}) must never be called by hermes-swarm")


class _StrictHostSettings:
    def __init__(self, values: dict[str, Any] | None = None) -> None:
        self._values = values or {}
        self.called_keys: list[str] = []

    def get(self, key: str) -> Any:
        self.called_keys.append(key)
        if key == "delegation.max_concurrent_children":
            raise AssertionError("dead host_settings.get('delegation.max_concurrent_children') probe must be removed")
        if key in self._values:
            return self._values[key]
        raise ValueError(f"Unsupported key: {key}")


class _RaisingPolicy:
    def _bind_guard(self, check: Any) -> None:
        self._check = check

    def check_write(self, path: Path) -> str | None:
        raise RuntimeError("policy engine unavailable")


class _ForbiddenRemotePolicy:
    def __init__(self) -> None:
        self.calls: list[Any] = []

    def _bind_guard(self, check: Any) -> None:
        self._check = check

    def check_write(self, path: Path) -> str | None:
        self.calls.append(path)
        raise AssertionError(f"local policy.check_write({path!r}) must NOT be called for remote_scoped")


class _CanaryRedaction:
    def __init__(self, canary: str) -> None:
        self.canary = canary
        self.calls = 0

    def _bind_guard(self, check: Any) -> None:
        self._check = check

    def redact(self, text: str) -> str:
        self.calls += 1
        return text.replace(self.canary, "[HOST_REDACTED]")


def _setup_child(
    services: FakeServices,
    host: TestHost,
    root: Path,
    ws: Path,
    *,
    owned_paths: list[str],
    read_only_paths: list[str] | None = None,
    workspace_mode: str | None = None,
    child_session_id: str = "child-1",
    parent_session_id: str = "sess-parent",
) -> tuple[str, str]:
    plan_args: dict[str, Any] = {
        "goal": "Child guard test",
        "workspace_root": str(root),
        "packets": [
            {
                "worker_id": "w1",
                "goal": "Edit allowed files",
                "owned_paths": owned_paths,
                "read_only_paths": list(read_only_paths or ()),
            }
        ],
    }
    if workspace_mode:
        plan_args["workspace_mode"] = workspace_mode
    plan = host.call_tool("swarm_plan", plan_args)
    assert isinstance(plan, dict)
    rid = plan["run_id"]
    pid = plan["packet_ids"][0]
    store = swarm_store.get_store(services)
    store.update_packet(pid, status="running", workspace_path=str(ws))
    store.record_child_started(
        child_session_id=child_session_id,
        parent_session_id=parent_session_id,
        child_subagent_id="sa-1",
        role="worker",
        run_id=rid,
        worker_id="w1",
        packet_id=pid,
    )
    return rid, pid


def _is_blocked(results: list[Any]) -> bool:
    return any(isinstance(item, dict) and item.get("action") == "block" for item in results)


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.invalid"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo, check=True)
    (repo / "src").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "a.py").write_text("A = 1\n", encoding="utf-8")
    (repo / "src" / "b.py").write_text("B = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)


# --- Item 1: RESERVED_TASK_PARAMETERS, no "key", strict [pkt:<id>] correlation ---


def test_delegate_task_payload_omits_key_and_matches_reserved_parameters(tmp_path: Path) -> None:
    assert swarm_delegation.RESERVED_TASK_PARAMETERS == PINNED_RESERVED_TASK_PARAMETERS
    backends_mm = _StrictBackends(
        "model_map",
        (
            BackendInfo(name="default", label="Default", summary="Built-in"),
            BackendInfo(name="model_map", label="Model Map", summary="Named routes", available=True),
        ),
    )
    svc = FakeServices(
        session_id="sess-res",
        cwd=tmp_path,
        backends=backends_mm,
        settings={"role_routes": {"coder": "fast"}},
    )
    with TestHost(plugin, services=svc) as host:
        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "No key in delegate_task",
                "workspace_root": str(tmp_path),
                "packets": [{"worker_id": "w1", "role": "coder", "goal": "Write module"}],
            },
        )
        disp = host.call_tool("swarm_dispatch", {"run_id": plan["run_id"], "provision_workspaces": False})
        task = disp["delegate_task_payload"]["tasks"][0]
        assert "key" not in task
        assert task["goal"].startswith(f"[pkt:{plan['packet_ids'][0]}] ")
        allowed = PINNED_RESERVED_TASK_PARAMETERS | {"option"}
        assert set(task.keys()).issubset(allowed)

    # Default backend omits option/profile/key too.
    built = swarm_delegation.build_delegate_task_payload(
        [{"goal": "[pkt:p1] Go", "key": "p1", "role": "coder", "undeclared": "x"}],
        role_routes={"coder": "fast"},
        backend_state=swarm_delegation.DelegationBackendState(selected="default", param_key=None),
    )
    assert set(built["tasks"][0].keys()).issubset(PINNED_RESERVED_TASK_PARAMETERS)
    assert "key" not in built["tasks"][0]
    assert "undeclared" not in built["tasks"][0]

    # Refusal retry strips ALL non-reserved keys (option, profile, key, route, extra).
    outcome = swarm_delegation.DelegationBatchOutcome(
        mode="background",
        refused=(swarm_delegation.DelegatedEntryTelemetry(task_index=0, refused=True, error="bad opt"),),
    )
    res = swarm_delegation.handle_partial_batch_refusals(
        [{"goal": "[pkt:p1] Go", "option": "bad", "key": "p1", "route": "x", "extra": 123}],
        outcome,
        fallback_to_default_route=True,
    )
    assert res.action == "retry_default_route"
    assert set(res.retry_tasks[0].keys()) == {"goal"}


def test_hooks_correlate_strictly_by_pkt_tag_never_positional(tmp_path: Path) -> None:
    svc = FakeServices(session_id="sess-corr", cwd=tmp_path)
    with TestHost(plugin, services=svc) as host:
        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Tag correlation",
                "workspace_root": str(tmp_path),
                "packets": [
                    {"worker_id": "w1", "goal": "Same goal", "owned_paths": ["a.py"]},
                    {"worker_id": "w2", "goal": "Same goal", "owned_paths": ["b.py"]},
                ],
            },
        )
        rid = plan["run_id"]
        disp = host.call_tool("swarm_dispatch", {"run_id": rid, "provision_workspaces": False})
        pid1, pid2 = disp["dispatched_packet_ids"]
        store = swarm_store.get_store(svc)

        # Bogus [pkt:unknown] MUST NOT bind to w1 or w2.
        host.fire_hook(
            subagent.started,
            {
                "parent_session_id": "sess-corr",
                "child_session_id": "child-ghost",
                "child_subagent_id": "sa-g",
                "child_role": "worker",
                "child_goal": "[pkt:does-not-exist] Same goal",
            },
        )
        ghost = store.get_child_session("child-ghost")
        assert ghost["packet_id"] == ""

        # Ambiguous identical goal without [pkt:<id>] MUST NOT bind arbitrarily.
        host.fire_hook(
            subagent.started,
            {
                "parent_session_id": "sess-corr",
                "child_session_id": "child-ambig",
                "child_subagent_id": "sa-a",
                "child_role": "worker",
                "child_goal": "Same goal",
            },
        )
        ambig = store.get_child_session("child-ambig")
        assert ambig["packet_id"] == ""

        # delegate_task ToolFinished with REVERSED task order in args["tasks"] correlates by [pkt:<id>], NOT index.
        host.fire_hook(
            tool.finished,
            {
                "session_id": "sess-corr",
                "tool_name": "delegate_task",
                "args": {
                    "tasks": [
                        {"goal": f"[pkt:{pid2}] Same goal"},
                    ]
                },
                "result": json.dumps(
                    {
                        "results": [
                            {
                                "task_index": 0,
                                "status": "completed",
                                "route": {"backend": "model_map", "label": "second-route"},
                            }
                        ]
                    }
                ),
            },
        )
        assert store.get_packet(rid, "w1")["route_label"] == ""
        assert store.get_packet(rid, "w2")["route_label"] == "second-route"


# --- Item 2: Relative-path write guard when ws_path != project_root (fail-closed ToolBlock) ---


def test_relative_write_blocked_in_isolated_worktree_including_patch_bodies(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    wt = root / ".swarm" / "worktrees" / "r1" / "w1"
    (wt / "src").mkdir(parents=True, exist_ok=True)
    (wt / "src" / "core.py").write_text("X = 1\n", encoding="utf-8")

    svc = FakeServices(session_id="sess-parent", cwd=root)
    with TestHost(plugin, services=svc) as host:
        _setup_child(svc, host, root, wt, owned_paths=["src/core.py"])

        # Relative write_file targeting owned path MUST be blocked with ws_path instruction.
        r1 = host.fire_hook(
            tool.before_call,
            {"session_id": "child-1", "tool_name": "write_file", "args": {"path": "src/core.py", "content": "X = 2"}},
        )
        assert _is_blocked(r1)
        assert str(wt) in next(x["message"] for x in r1 if isinstance(x, dict))

        # Relative V4A patch body MUST be blocked.
        r2 = host.fire_hook(
            tool.before_call,
            {"session_id": "child-1", "tool_name": "patch", "args": {"patch": "*** Update File: src/core.py\n@@\n-X = 1\n+X = 2\n"}},
        )
        assert _is_blocked(r2)

        # Relative unified diff body MUST be blocked.
        r3 = host.fire_hook(
            tool.before_call,
            {"session_id": "child-1", "tool_name": "apply_patch", "args": {"diff": "--- a/src/core.py\n+++ b/src/core.py\n@@ -1 +1 @@\n-X = 1\n+X = 2\n"}},
        )
        assert _is_blocked(r3)

        # Absolute path anchored at wt for owned file IS allowed.
        r4 = host.fire_hook(
            tool.before_call,
            {"session_id": "child-1", "tool_name": "write_file", "args": {"path": str(wt / "src" / "core.py"), "content": "X = 2"}},
        )
        assert all(x is None for x in r4)


# --- Items 5 & 8-hooks: allow_swarm_artifacts=False, empty targets, policy error, remote_scoped, parsers ---


def test_worker_cannot_write_swarm_artifacts_even_with_broad_owned_paths(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir(parents=True, exist_ok=True)
    svc = FakeServices(session_id="sess-parent", cwd=root)
    with TestHost(plugin, services=svc) as host:
        _setup_child(svc, host, root, root, owned_paths=[".swarm/**"])
        res = host.fire_hook(
            tool.before_call,
            {
                "session_id": "child-1",
                "tool_name": "write_file",
                "args": {"path": str(root / ".swarm" / "artifacts" / "r1" / "HANDOVER.md"), "content": "spoof"},
            },
        )
        assert _is_blocked(res)


def test_empty_targets_and_policy_exception_fail_closed(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True, exist_ok=True)
    (root / "src" / "core.py").write_text("X = 1\n", encoding="utf-8")

    # Empty targets fail closed.
    svc = FakeServices(session_id="sess-parent", cwd=root)
    with TestHost(plugin, services=svc) as host:
        _setup_child(svc, host, root, root, owned_paths=["src/core.py"])
        r_empty = host.fire_hook(
            tool.before_call,
            {"session_id": "child-1", "tool_name": "write_file", "args": {"content": "orphan"}},
        )
        assert _is_blocked(r_empty)

        r_garbage_patch = host.fire_hook(
            tool.before_call,
            {"session_id": "child-1", "tool_name": "apply_patch", "args": {"diff": "not a real diff"}},
        )
        assert _is_blocked(r_garbage_patch)

    # policy.check_write raising MUST fail closed (ToolBlock).
    svc_pol = FakeServices(session_id="sess-parent", cwd=root, policy=_RaisingPolicy())
    with TestHost(plugin, services=svc_pol) as host:
        _setup_child(svc_pol, host, root, root, owned_paths=["src/core.py"])
        r_pol = host.fire_hook(
            tool.before_call,
            {"session_id": "child-1", "tool_name": "write_file", "args": {"path": str(root / "src" / "core.py"), "content": "X = 2"}},
        )
        assert _is_blocked(r_pol)


def test_remote_scoped_skips_local_policy_check_write(tmp_path: Path) -> None:
    pol = _ForbiddenRemotePolicy()
    svc = FakeServices(session_id="sess-parent", cwd=tmp_path, policy=pol)
    with TestHost(plugin, services=svc) as host:
        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Remote scoped check",
                "workspace_root": str(tmp_path),
                "workspace_mode": "remote_scoped",
                "packets": [{"worker_id": "w1", "goal": "Edit remote file", "owned_paths": ["src/app.py"]}],
            },
        )
        rid = plan["run_id"]
        pid = plan["packet_ids"][0]
        store = swarm_store.get_store(svc)
        store.update_packet(pid, status="running", workspace_path="/workspace/app")
        store.record_child_started(
            child_session_id="child-rem",
            parent_session_id="sess-parent",
            child_subagent_id="sa-r",
            role="worker",
            run_id=rid,
            worker_id="w1",
            packet_id=pid,
        )

        # Allowed POSIX write inside owned_paths must NOT invoke local policy.check_write.
        ok = host.fire_hook(
            tool.before_call,
            {"session_id": "child-rem", "tool_name": "write_file", "args": {"path": "src/app.py", "content": "ok"}},
        )
        assert all(x is None for x in ok)
        assert pol.calls == []

        # Unowned POSIX write is blocked without calling local policy.check_write.
        blk = host.fire_hook(
            tool.before_call,
            {"session_id": "child-rem", "tool_name": "write_file", "args": {"path": "src/secret.py", "content": "no"}},
        )
        assert _is_blocked(blk)
        assert pol.calls == []


def test_hardened_diff_parser_and_terminal_guard(tmp_path: Path) -> None:
    # 1. Single a/ or b/ strip only.
    t_double_prefix = swarm_hooks._extract_target_paths(
        {"diff": "--- a/a/foo.py\n+++ b/b/bar.py\n@@ -1 +1 @@\n-1\n+2\n"}
    )
    assert "a/foo.py" in t_double_prefix
    assert "b/bar.py" in t_double_prefix

    # 2. diff --git, copy from/to, C-quoted octal path, trailing timestamp.
    t_complex = swarm_hooks._extract_target_paths(
        {
            "diff": (
                "diff --git a/src/one.py b/src/two.py\n"
                "copy from src/orig.py\n"
                "copy to src/dest.py\n"
                '+++ "b/secrets\\056env"\t2026-01-01 00:00:00 +0000\n'
                "+++ b/src/stamped.py\t2026-01-01 00:00:00 +0000\n"
            )
        }
    )
    assert "src/one.py" in t_complex
    assert "src/two.py" in t_complex
    assert "src/orig.py" in t_complex
    assert "src/dest.py" in t_complex
    assert "secrets.env" in t_complex
    assert "src/stamped.py" in t_complex

    # 3. Terminal guard in isolated worktree.
    root = tmp_path / "repo"
    wt = root / ".swarm" / "worktrees" / "r1" / "w1"
    wt.mkdir(parents=True, exist_ok=True)
    svc = FakeServices(session_id="sess-parent", cwd=root)
    with TestHost(plugin, services=svc) as host:
        _setup_child(svc, host, root, wt, owned_paths=["src/core.py"])
        for bad_cmd in (
            'git.exe -c "a b" push origin main',
            'git -c core.pager=cat config user.name evil',
            "git update-ref refs/heads/main HEAD",
            "git remote add origin https://example.invalid/repo.git",
            "git branch -f main HEAD",
            "git branch -D feature",
            "cat ../other.py",
            r"type ..\secret.py",
        ):
            res = host.fire_hook(
                tool.before_call,
                {"session_id": "child-1", "tool_name": "terminal", "args": {"command": bad_cmd, "workdir": str(wt)}},
            )
            assert _is_blocked(res), f"expected block for command: {bad_cmd}"

        # Safe commands remain allowed.
        for ok_cmd in ("git status", "git branch --show-current", "pytest -q"):
            res = host.fire_hook(
                tool.before_call,
                {"session_id": "child-1", "tool_name": "terminal", "args": {"command": ok_cmd, "workdir": str(wt)}},
            )
            assert all(x is None for x in res), f"unexpected block for command: {ok_cmd}"

        # workdir.resolve() raising OSError -> fail-closed ToolBlock.
        real_resolve = Path.resolve

        def _fail_wt_resolve(self: Path, *args: Any, **kwargs: Any) -> Path:
            if self == wt:
                raise OSError("bad symlink")
            return real_resolve(self, *args, **kwargs)

        with patch.object(Path, "resolve", new=_fail_wt_resolve):
            res_err = host.fire_hook(
                tool.before_call,
                {"session_id": "child-1", "tool_name": "terminal", "args": {"command": "pytest", "workdir": str(wt)}},
            )
            assert _is_blocked(res_err)


# --- Item 7-hooks: 429 cooldown blocks delegate_task + mutate_circuit_breaker ---


def test_transient_429_cooldown_blocks_delegate_task_and_uses_mutate_circuit_breaker(tmp_path: Path) -> None:
    svc = FakeServices(session_id="sess-cb", cwd=tmp_path)
    with TestHost(plugin, services=svc) as host:
        plan = host.call_tool(
            "swarm_plan",
            {"goal": "CB test", "workspace_root": str(tmp_path), "packets": [{"worker_id": "w1", "goal": "Work"}]},
        )
        rid = plan["run_id"]
        store = swarm_store.get_store(svc)
        import time

        store.save_circuit_breaker(
            rid,
            {
                "tripped": True,
                "category": "transient_capacity",
                "reason": "HTTP 429 rate limited",
                "retry_after_s": 60.0,
                "retry_after_until": time.time() + 60.0,
                "adaptive_concurrency": 2,
                "consecutive_failures": 1,
                "consecutive_successes": 0,
                "preserved_completed_packets": 0,
            },
        )
        blk = host.fire_hook(
            tool.before_call,
            {"session_id": "sess-cb", "tool_name": "delegate_task", "args": {"tasks": [{"goal": "x"}]}},
        )
        assert _is_blocked(blk)
        assert "transient_capacity" in next(x["message"] for x in blk if isinstance(x, dict))

        # Verify on_model_request_finished and on_model_request_failed route through store.mutate_circuit_breaker.
        recorded_calls: list[tuple[str, Any]] = []

        def _fake_mutate(run_id: str, mutator: Any, *, services: Any = None) -> dict[str, Any]:
            recorded_calls.append((run_id, services))
            current = store.get_circuit_breaker(run_id)
            updated = mutator(current)
            store.save_circuit_breaker(run_id, updated)
            return updated

        with patch.object(store, "mutate_circuit_breaker", side_effect=_fake_mutate):
            host.fire_hook(
                model.request.failed,
                {
                    "session_id": "sess-cb",
                    "provider": "demo",
                    "model": "demo-m",
                    "api_call_count": 1,
                    "started_at": 1.0,
                    "ended_at": 2.0,
                    "api_duration": 1.0,
                    "status_code": 429,
                    "reason": "rate_limit",
                    "error": {"code": "429", "message": "slow down", "headers": {"Retry-After": "30"}},
                },
            )
            host.fire_hook(
                model.request.finished,
                {
                    "session_id": "sess-cb",
                    "provider": "demo",
                    "model": "demo-m",
                    "response_model": "demo-m",
                    "api_call_count": 1,
                    "started_at": 1.0,
                    "ended_at": 2.0,
                    "api_duration": 1.0,
                    "message_count": 2,
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                    "assistant_message": {"role": "assistant", "content": "ok"},
                    "assistant_content_chars": 2,
                    "assistant_tool_call_count": 0,
                },
            )
        assert len(recorded_calls) == 2
        assert all(call_rid == rid and call_svc is not None for call_rid, call_svc in recorded_calls)


# --- swarm_config cleanup ---


def test_swarm_config_removes_plugin_id_and_dead_probes(tmp_path: Path) -> None:
    assert not hasattr(swarm_config, "PLUGIN_ID")
    bk = _StrictBackends(section_data={"max_concurrent_children": 14})
    hs = _StrictHostSettings()
    svc = FakeServices(host_settings=hs, backends=bk)
    assert swarm_config.resolve_max_concurrent_children(svc.to_services()) == (14, "delegation_section")
    assert bk.config_called is False
    assert "delegation.max_concurrent_children" not in hs.called_keys
    svc.dispose()

    # Profile config.yaml fallback works without touching backends.config or dead host_settings key.
    prof = tmp_path / "prof"
    prof.mkdir()
    (prof / "config.yaml").write_text("delegation:\n  max_concurrent_children: 16\n", encoding="utf-8")
    bk2 = _StrictBackends(section_data={})
    svc2 = FakeServices(profile_home=prof, host_settings=_StrictHostSettings(), backends=bk2)
    assert swarm_config.resolve_max_concurrent_children(svc2.to_services()) == (16, "profile_config")
    assert bk2.config_called is False
    svc2.dispose()


# --- Items 4-tools, 6-tools, 9-tools, 11-tools ---


def test_dispatch_packet_ids_validation_rollback_and_reclaim(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir(parents=True, exist_ok=True)
    (root / "a.py").write_text("A=1\n", encoding="utf-8")
    (root / "b.py").write_text("B=1\n", encoding="utf-8")

    svc = FakeServices(session_id="sess-disp", cwd=root)
    with TestHost(plugin, services=svc) as host:
        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Dispatch validations",
                "workspace_root": str(root),
                "workspace_mode": "isolated_copy",
                "packets": [
                    {"worker_id": "w1", "goal": "Step 1", "owned_paths": ["a.py"]},
                    {"worker_id": "w2", "goal": "Step 2", "owned_paths": ["b.py"], "depends_on": ["w1"]},
                ],
            },
        )
        rid = plan["run_id"]
        store = swarm_store.get_store(svc)

        # Explicit packet_ids with unsatisfied DAG dep is rejected.
        dag_err = host.call_tool("swarm_dispatch", {"run_id": rid, "packet_ids": ["w2"]})
        assert isinstance(dag_err, ToolError)
        assert dag_err.details["code"] == "dag_blocked"

        # Disallowed status (completed) rejected on explicit packet_ids.
        store.update_packet(plan["packet_ids"][0], status="completed")
        st_err = host.call_tool("swarm_dispatch", {"run_id": rid, "packet_ids": ["w1"]})
        assert isinstance(st_err, ToolError)
        assert st_err.details["code"] == "invalid_packet_status"

        # Re-dispatching failed packet resets stale refused/error/finished_at/verify_verdict.
        store.update_packet(
            plan["packet_ids"][0],
            status="failed",
            refused=True,
            error="old boom",
            finished_at=1234.0,
            verify_verdict={"ok": False},
        )
        reclaimed_calls: list[int] = []
        with patch.object(
            store,
            "reclaim_stale_running_packets",
            side_effect=lambda *a, **kw: reclaimed_calls.append(kw.get("timeout_s", -1)) or [],
        ):
            ok_d = host.call_tool("swarm_dispatch", {"run_id": rid, "packet_ids": ["w1"], "provision_workspaces": False})
        assert isinstance(ok_d, dict) and ok_d["ok"] is True
        assert reclaimed_calls == [600]
        p1 = store.get_packet(rid, "w1")
        assert p1["error"] == ""
        assert p1["refused"] is False
        assert float(p1["finished_at"] or 0.0) == 0.0
        assert p1["verify_verdict"] in (None, {})

    # Mid-wave provision failure rolls back previously created workspace and commits 0 dispatched packets.
    root2 = tmp_path / "repo2"
    root2.mkdir(parents=True, exist_ok=True)
    (root2 / "a.py").write_text("A=1\n", encoding="utf-8")
    (root2 / "b.py").write_text("B=1\n", encoding="utf-8")
    svc2 = FakeServices(session_id="sess-rb", cwd=root2)
    with TestHost(plugin, services=svc2) as host:
        plan2 = host.call_tool(
            "swarm_plan",
            {
                "goal": "Partial provision rollback",
                "workspace_root": str(root2),
                "workspace_mode": "isolated_copy",
                "packets": [
                    {"worker_id": "w1", "goal": "One", "owned_paths": ["a.py"]},
                    {"worker_id": "w2", "goal": "Two", "owned_paths": ["b.py"]},
                ],
            },
        )
        rid2 = plan2["run_id"]
        real_prov = swarm_workspace.provision_non_git_workspace
        seen_count = 0

        def _fail_on_second(*args: Any, **kwargs: Any) -> Any:
            nonlocal seen_count
            seen_count += 1
            if seen_count == 2:
                raise swarm_workspace.WorkspaceError("disk full on second worker")
            return real_prov(*args, **kwargs)

        with patch.object(swarm_workspace, "provision_non_git_workspace", side_effect=_fail_on_second):
            rb_err = host.call_tool("swarm_dispatch", {"run_id": rid2, "provision_workspaces": True})
        assert isinstance(rb_err, ToolError)
        assert rb_err.details["code"] == "workspace_provision_failed"
        store2 = swarm_store.get_store(svc2)
        statuses = [p["status"] for p in store2.list_packets(rid2, include_manifests=False)]
        assert statuses == ["queued", "queued"]
        w1_dir = root2 / ".swarm" / "workspaces" / rid2 / "w1"
        assert not w1_dir.exists()


def test_integrate_preserves_undo_on_cleanup_oserror_and_atomic_redacted_capsule(tmp_path: Path) -> None:
    repo = tmp_path / "gitrepo"
    _init_git_repo(repo)
    canary = "CANARY_SECRET_XYZ_987654321"
    redactor = _CanaryRedaction(canary)
    svc = FakeServices(session_id="sess-undo-err", cwd=repo, redaction=redactor)
    with TestHost(plugin, services=svc) as host:
        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Undo preservation",
                "workspace_root": str(repo),
                "workspace_mode": "git_worktree",
                "packets": [{"worker_id": "w1", "goal": f"Edit a.py {canary}", "owned_paths": ["src/a.py"]}],
            },
        )
        rid = plan["run_id"]
        disp = host.call_tool("swarm_dispatch", {"run_id": rid, "provision_workspaces": True})
        wt = Path(disp["workspaces"][0]["workspace_path"])
        (wt / "src" / "a.py").write_text("A = 2\n", encoding="utf-8")
        subprocess.run(["git", "add", "src/a.py"], cwd=wt, check=True)
        subprocess.run(["git", "commit", "-m", "w1"], cwd=wt, check=True, capture_output=True)
        sub = host.call_tool(
            "swarm_submit",
            {
                "run_id": rid,
                "worker_id": "w1",
                "status": "completed",
                "summary": f"Updated a.py token={canary}",
                "changed_files": ["src/a.py"],
                "verification": {"passed": True, "commands": ["pytest"]},
            },
        )
        assert canary not in json.dumps(sub["oracle_report"])

        replace_calls: list[str] = []
        real_replace = os.replace

        def _spy_replace(src: Any, dst: Any) -> None:
            replace_calls.append(str(dst))
            real_replace(src, dst)

        with (
            patch.object(swarm_workspace, "cleanup_git_worktree", side_effect=OSError("Windows AV lock")),
            patch.object(os, "replace", side_effect=_spy_replace),
        ):
            integ = host.call_tool("swarm_integrate", {"run_id": rid, "apply": True, "cleanup_workspaces": True})
        assert isinstance(integ, dict) and integ["ok"] is True
        store = swarm_store.get_store(svc)
        run = store.get_run(rid)
        assert run["undo_status"] == "available"
        assert run["pre_integrate_ref"]
        assert any(dst.endswith("proof_capsule.json") for dst in replace_calls)
        capsule_path = repo / integ["proof_capsule_path"]
        assert capsule_path.is_file()
        assert canary not in capsule_path.read_text(encoding="utf-8")
        assert redactor.calls > 0


def test_integrate_blocks_empty_conflicting_files_and_multi_builder_verifier(tmp_path: Path) -> None:
    repo = tmp_path / "gitrepo2"
    _init_git_repo(repo)
    svc = FakeServices(session_id="sess-mb", cwd=repo)
    with TestHost(plugin, services=svc) as host:
        # Multi-builder verifier in git_worktree mode must fail explicitly (never silently pick branch[0]).
        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Multi-builder verifier",
                "workspace_root": str(repo),
                "workspace_mode": "git_worktree",
                "packets": [
                    {"worker_id": "b1", "goal": "Edit a", "owned_paths": ["src/a.py"]},
                    {"worker_id": "b2", "goal": "Edit b", "owned_paths": ["src/b.py"]},
                    {"worker_id": "v1", "role": "verifier", "packet_kind": "verifier", "goal": "Verify both", "depends_on": ["b1", "b2"]},
                ],
            },
        )
        rid = plan["run_id"]
        d_b = host.call_tool("swarm_dispatch", {"run_id": rid, "provision_workspaces": True})
        for ws in d_b["workspaces"]:
            p = Path(ws["workspace_path"])
            target = "a.py" if ws["worker_id"] == "b1" else "b.py"
            (p / "src" / target).write_text("X = 9\n", encoding="utf-8")
            subprocess.run(["git", "add", f"src/{target}"], cwd=p, check=True)
            subprocess.run(["git", "commit", "-m", ws["worker_id"]], cwd=p, check=True, capture_output=True)
            host.call_tool(
                "swarm_submit",
                {
                    "run_id": rid,
                    "worker_id": ws["worker_id"],
                    "status": "completed",
                    "summary": "done",
                    "changed_files": [f"src/{target}"],
                    "verification": {"passed": True, "commands": ["pytest"]},
                },
            )
        v_err = host.call_tool("swarm_dispatch", {"run_id": rid, "provision_workspaces": True})
        assert isinstance(v_err, ToolError)
        assert v_err.details["code"] == "multi_builder_verifier_unsupported"

        # Empty conflicting_files blocks cleanly without emitting bogus refinery packet.
        fake_check = swarm_workspace.MergeCheckResult(
            clean=False,
            base_ref="HEAD",
            branch_ref="swarm/test",
            conflicting_files=(),
            summary="merge-tree fatal failure",
        )
        with patch.object(swarm_workspace, "check_merge_conflicts_dry_run", return_value=fake_check):
            res = host.call_tool("swarm_integrate", {"run_id": rid, "apply": True, "emit_refinery": True})
        assert isinstance(res, dict)
        assert res["clean"] is False
        assert res["refinery_packet_ids"] == []
        assert len(res["conflicts"]) == 2


def test_integrate_skips_unprovisionable_multi_builder_verifier_and_merges_builders(
    tmp_path: Path,
) -> None:
    """Deadlock regression: a queued multi-builder verifier in git_worktree mode can never be
    dispatched (swarm_dispatch refuses it), so it must NOT block the builder merges it depends on.
    The gate skips it, merges the builders cleanly, and surfaces the skipped verifier."""
    repo = tmp_path / "gitrepo-dl"
    _init_git_repo(repo)
    svc = FakeServices(session_id="sess-dl", cwd=repo)
    with TestHost(plugin, services=svc) as host:
        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Deadlock repro",
                "workspace_root": str(repo),
                "workspace_mode": "git_worktree",
                "packets": [
                    {"worker_id": "b1", "goal": "Edit a", "owned_paths": ["src/a.py"]},
                    {"worker_id": "b2", "goal": "Edit b", "owned_paths": ["src/b.py"]},
                    {
                        "worker_id": "v1",
                        "role": "verifier",
                        "packet_kind": "verifier",
                        "goal": "Verify both",
                        "depends_on": ["b1", "b2"],
                    },
                ],
            },
        )
        rid = plan["run_id"]
        d_b = host.call_tool("swarm_dispatch", {"run_id": rid, "provision_workspaces": True})
        for ws in d_b["workspaces"]:
            p = Path(ws["workspace_path"])
            target = "a.py" if ws["worker_id"] == "b1" else "b.py"
            (p / "src" / target).write_text("X = 9\n", encoding="utf-8")
            subprocess.run(["git", "add", f"src/{target}"], cwd=p, check=True)
            subprocess.run(["git", "commit", "-m", ws["worker_id"]], cwd=p, check=True, capture_output=True)
            host.call_tool(
                "swarm_submit",
                {
                    "run_id": rid,
                    "worker_id": ws["worker_id"],
                    "status": "completed",
                    "summary": "done",
                    "changed_files": [f"src/{target}"],
                    "verification": {"passed": True, "commands": ["pytest"]},
                },
            )
        # Precondition: the multi-builder verifier cannot be dispatched.
        v_err = host.call_tool("swarm_dispatch", {"run_id": rid, "provision_workspaces": True})
        assert isinstance(v_err, ToolError)
        assert v_err.details["code"] == "multi_builder_verifier_unsupported"

        # The deadlock: integrate must not be blocked forever by the un-dispatchable verifier.
        integ = host.call_tool("swarm_integrate", {"run_id": rid, "apply": True})
        assert isinstance(integ, dict)
        # Builders merged cleanly despite the queued multi-builder verifier.
        assert integ["clean"] is True
        assert integ["conflicts"] == []
        # The skipped verifier is surfaced so the coordinator knows verification did not run.
        assert "v1" in (integ.get("skipped_verifiers") or [])
        # Builder packets landed on master (a second integrate finds nothing left to merge).
        again = host.call_tool("swarm_integrate", {"run_id": rid, "apply": True})
        assert again["clean"] is True
        assert again["reports"] == [] or all(
            r.get("packet_kind") == "verifier" for r in again["reports"]
        )


def test_dispatch_after_integrate_provisions_multi_builder_verifier_against_merged_tree(
    tmp_path: Path,
) -> None:
    """A multi-builder verifier is refused while its builders are un-integrated, but once
    swarm_integrate merges every builder the verifier must dispatch against the merged tree
    (base HEAD) instead of being rejected forever."""
    repo = tmp_path / "gitrepo-mb-postint"
    _init_git_repo(repo)
    svc = FakeServices(session_id="sess-mbpost", cwd=repo)
    with TestHost(plugin, services=svc) as host:
        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Post-integrate multi-builder verification",
                "workspace_root": str(repo),
                "workspace_mode": "git_worktree",
                "packets": [
                    {"worker_id": "b1", "goal": "Edit a", "owned_paths": ["src/a.py"]},
                    {"worker_id": "b2", "goal": "Edit b", "owned_paths": ["src/b.py"]},
                    {
                        "worker_id": "v1",
                        "role": "verifier",
                        "packet_kind": "verifier",
                        "goal": "Verify both",
                        "depends_on": ["b1", "b2"],
                    },
                ],
            },
        )
        rid = plan["run_id"]
        d_b = host.call_tool("swarm_dispatch", {"run_id": rid, "provision_workspaces": True})
        for ws in d_b["workspaces"]:
            p = Path(ws["workspace_path"])
            target = "a.py" if ws["worker_id"] == "b1" else "b.py"
            (p / "src" / target).write_text("X = 9\n", encoding="utf-8")
            subprocess.run(["git", "add", f"src/{target}"], cwd=p, check=True)
            subprocess.run(["git", "commit", "-m", ws["worker_id"]], cwd=p, check=True, capture_output=True)
            host.call_tool(
                "swarm_submit",
                {
                    "run_id": rid,
                    "worker_id": ws["worker_id"],
                    "status": "completed",
                    "summary": "done",
                    "changed_files": [f"src/{target}"],
                    "verification": {"passed": True, "commands": ["pytest"]},
                },
            )
        # Precondition: while builders are only 'completed', the multi-builder verifier is refused.
        v_err = host.call_tool("swarm_dispatch", {"run_id": rid, "provision_workspaces": True})
        assert isinstance(v_err, ToolError)
        assert v_err.details["code"] == "multi_builder_verifier_unsupported"

        integ = host.call_tool("swarm_integrate", {"run_id": rid, "apply": True})
        assert isinstance(integ, dict)
        assert integ["clean"] is True
        assert "v1" in (integ.get("skipped_verifiers") or [])
        # Clean responses stay strictly additive: no blocked_by key.
        assert "blocked_by" not in integ

        # All builders are now integrated: the verifier must dispatch against the merged tree.
        d_v = host.call_tool("swarm_dispatch", {"run_id": rid, "provision_workspaces": True})
        assert isinstance(d_v, dict)
        assert [w["worker_id"] for w in d_v["workspaces"]] == ["v1"]
        v_ws = Path(d_v["workspaces"][0]["workspace_path"])
        assert v_ws.is_dir()
        assert (v_ws / "src" / "a.py").read_text(encoding="utf-8") == "X = 9\n"
        assert (v_ws / "src" / "b.py").read_text(encoding="utf-8") == "X = 9\n"


def test_verifier_dispatch_after_integrate_uses_integrated_tree_scope_in_isolated_copy(
    tmp_path: Path,
) -> None:
    """Non-Git modes have no multi-branch refusal: provisioning always snapshots the run's
    current tree, so a verifier dispatched after integration verifies the merged project root."""
    proj = tmp_path / "copy-mb-postint"
    (proj / "src").mkdir(parents=True)
    (proj / "src" / "a.py").write_text("A = 1\n", encoding="utf-8")
    (proj / "src" / "b.py").write_text("B = 1\n", encoding="utf-8")
    svc = FakeServices(session_id="sess-mbng", cwd=proj)
    with TestHost(plugin, services=svc) as host:
        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Non-git post-integrate verification scope",
                "workspace_root": str(proj),
                "workspace_mode": "isolated_copy",
                "packets": [
                    {"worker_id": "b1", "goal": "Edit a", "owned_paths": ["src/a.py"]},
                    {"worker_id": "b2", "goal": "Edit b", "owned_paths": ["src/b.py"]},
                    {
                        "worker_id": "v1",
                        "role": "verifier",
                        "packet_kind": "verifier",
                        "goal": "Verify both",
                        "depends_on": ["b1", "b2"],
                    },
                ],
            },
        )
        rid = plan["run_id"]
        d_b = host.call_tool("swarm_dispatch", {"run_id": rid, "provision_workspaces": True})
        for ws in d_b["workspaces"]:
            p = Path(ws["workspace_path"])
            target = "a.py" if ws["worker_id"] == "b1" else "b.py"
            (p / "src" / target).write_text("X = 9\n", encoding="utf-8")
            host.call_tool(
                "swarm_submit",
                {
                    "run_id": rid,
                    "worker_id": ws["worker_id"],
                    "status": "completed",
                    "summary": "done",
                    "changed_files": [f"src/{target}"],
                    "verification": {"passed": True, "commands": ["pytest"]},
                },
            )
        # The non-Git integrate gate keeps builders unmerged while a verifier is queued; a
        # refused verifier is re-dispatchable, so park it to let the builders integrate first.
        store = swarm_store.get_store(svc)
        v_pid = next(
            p["packet_id"]
            for p in store.list_packets(rid, include_manifests=False)
            if p["worker_id"] == "v1"
        )
        store.update_packet(v_pid, status="refused")
        integ = host.call_tool("swarm_integrate", {"run_id": rid, "apply": True})
        assert isinstance(integ, dict)
        assert integ["clean"] is True
        assert (proj / "src" / "a.py").read_text(encoding="utf-8") == "X = 9\n"
        assert (proj / "src" / "b.py").read_text(encoding="utf-8") == "X = 9\n"

        d_v = host.call_tool(
            "swarm_dispatch", {"run_id": rid, "provision_workspaces": True, "packet_ids": [v_pid]}
        )
        assert isinstance(d_v, dict)
        v_ws = Path(d_v["workspaces"][0]["workspace_path"])
        assert (v_ws / "src" / "a.py").read_text(encoding="utf-8") == "X = 9\n"
        assert (v_ws / "src" / "b.py").read_text(encoding="utf-8") == "X = 9\n"


def test_integrate_blocked_response_exposes_literal_blocked_by_reasons(tmp_path: Path) -> None:
    """A blocked integrate must carry a literal 'blocked_by' key with the gate reason so
    consumers do not have to parse conflicts[].summary prose."""
    repo = tmp_path / "gitrepo-blockedby"
    _init_git_repo(repo)
    svc = FakeServices(session_id="sess-bby", cwd=repo)
    with TestHost(plugin, services=svc) as host:
        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "blocked_by surfacing",
                "workspace_root": str(repo),
                "workspace_mode": "git_worktree",
                "packets": [
                    {"worker_id": "b1", "goal": "Edit a", "owned_paths": ["src/a.py"]},
                    {
                        "worker_id": "v1",
                        "role": "verifier",
                        "packet_kind": "verifier",
                        "goal": "Verify",
                        "depends_on": ["b1"],
                    },
                ],
            },
        )
        rid = plan["run_id"]
        d_b = host.call_tool("swarm_dispatch", {"run_id": rid, "provision_workspaces": True})
        ws = d_b["workspaces"][0]
        p = Path(ws["workspace_path"])
        (p / "src" / "a.py").write_text("X = 9\n", encoding="utf-8")
        subprocess.run(["git", "add", "src/a.py"], cwd=p, check=True)
        subprocess.run(["git", "commit", "-m", "b1"], cwd=p, check=True, capture_output=True)
        host.call_tool(
            "swarm_submit",
            {
                "run_id": rid,
                "worker_id": "b1",
                "status": "completed",
                "summary": "done",
                "changed_files": ["src/a.py"],
                "verification": {"passed": True, "commands": ["pytest"]},
            },
        )
        # v1 is queued (dispatchable single-builder verifier) -> gate blocks b1's merge.
        res = host.call_tool("swarm_integrate", {"run_id": rid, "apply": True})
        assert isinstance(res, dict)
        assert res["clean"] is False
        assert isinstance(res.get("blocked_by"), list) and res["blocked_by"]
        assert any("v1" in reason for reason in res["blocked_by"])
        # Existing shape unchanged: conflicts still carry the same reason in summary.
        assert res["conflicts"][0]["verification_failed"] is True
        assert res["blocked_by"][0] == res["conflicts"][0]["summary"]


def test_control_undo_claims_atomically_marks_branch_deleted_reverted_and_cleans_remote_artifacts(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "gitrepo3"
    _init_git_repo(repo)
    svc = FakeServices(session_id="sess-ctrl", cwd=repo)
    with TestHost(plugin, services=svc) as host:
        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Undo claim test",
                "workspace_root": str(repo),
                "workspace_mode": "git_worktree",
                "packets": [{"worker_id": "w1", "goal": "Edit a", "owned_paths": ["src/a.py"]}],
            },
        )
        rid = plan["run_id"]
        disp = host.call_tool("swarm_dispatch", {"run_id": rid, "provision_workspaces": True})
        wt = Path(disp["workspaces"][0]["workspace_path"])
        (wt / "src" / "a.py").write_text("A = 42\n", encoding="utf-8")
        subprocess.run(["git", "add", "src/a.py"], cwd=wt, check=True)
        subprocess.run(["git", "commit", "-m", "w1"], cwd=wt, check=True, capture_output=True)
        host.call_tool(
            "swarm_submit",
            {
                "run_id": rid,
                "worker_id": "w1",
                "status": "completed",
                "summary": "done",
                "changed_files": ["src/a.py"],
                "verification": {"passed": True, "commands": ["pytest"]},
            },
        )
        host.call_tool("swarm_integrate", {"run_id": rid, "apply": True, "cleanup_workspaces": True})
        store = swarm_store.get_store(svc)

        # claim_undo called atomically; since cleanup_workspaces deleted branch, packet becomes 'reverted'.
        claimed_rids: list[str] = []

        def _fake_claim(run_id: str) -> tuple[bool, dict[str, Any] | str]:
            claimed_rids.append(run_id)
            run = store.get_run(run_id)
            if run is None or run.get("undo_status") != "available":
                return False, "already undoing"
            store.update_run_integration(run_id, undo_status="undoing")
            return True, dict(run)

        with patch.object(store, "claim_undo", side_effect=_fake_claim):
            undone = host.call_tool("swarm_control", {"action": "undo", "run_id": rid})
        assert isinstance(undone, dict) and undone["ok"] is True
        assert claimed_rids == [rid]
        assert store.get_packet(rid, "w1")["status"] == "reverted"

    # remote_artifacts cleaned up on swarm_control(action='cleanup').
    svc_rem = FakeServices(session_id="sess-rem-gc", cwd=tmp_path)
    with TestHost(plugin, services=svc_rem) as host:
        plan_rem = host.call_tool(
            "swarm_plan",
            {
                "goal": "Remote GC",
                "workspace_root": str(tmp_path),
                "workspace_mode": "remote_scoped",
                "packets": [{"worker_id": "w1", "goal": "Remote edit", "owned_paths": ["src/x.py"]}],
            },
        )
        rid_rem = plan_rem["run_id"]
        store_rem = swarm_store.get_store(svc_rem)
        rem_art = store_rem.db_path.parent / "remote_artifacts" / ".swarm" / "artifacts" / rid_rem
        rem_art.mkdir(parents=True, exist_ok=True)
        (rem_art / "report.md").write_text("verbose", encoding="utf-8")
        cl = host.call_tool("swarm_control", {"action": "cleanup", "run_id": rid_rem})
        assert isinstance(cl, dict) and cl["ok"] is True
        assert not rem_art.exists()


def _plan_dispatch_submit_integrate(host, svc, repo: Path, session: str) -> str:
    """Plan -> dispatch -> submit -> integrate one packet so undo_status='available'."""
    plan = host.call_tool(
        "swarm_plan",
        {
            "goal": "Undo post-status",
            "workspace_root": str(repo),
            "workspace_mode": "git_worktree",
            "packets": [{"worker_id": "w1", "goal": "Edit a", "owned_paths": ["src/a.py"]}],
        },
    )
    rid = plan["run_id"]
    disp = host.call_tool("swarm_dispatch", {"run_id": rid, "provision_workspaces": True})
    wt = Path(disp["workspaces"][0]["workspace_path"])
    (wt / "src" / "a.py").write_text("A = 42\n", encoding="utf-8")
    subprocess.run(["git", "add", "src/a.py"], cwd=wt, check=True)
    subprocess.run(["git", "commit", "-m", "w1"], cwd=wt, check=True, capture_output=True)
    host.call_tool(
        "swarm_submit",
        {
            "run_id": rid,
            "worker_id": "w1",
            "status": "completed",
            "summary": "done",
            "changed_files": ["src/a.py"],
            "verification": {"passed": True, "commands": ["pytest"]},
        },
    )
    host.call_tool("swarm_integrate", {"run_id": rid, "apply": True, "cleanup_workspaces": True})
    return rid


def test_control_undo_returns_run_to_running_so_coordinator_can_continue(tmp_path: Path) -> None:
    """Red-before-green: undo rolls back the integration, so the run must return to
    'running' (not 'paused') and let the coordinator continue without a forced extra
    resume. 'paused' is reserved for deliberate operator pauses / breaker trips."""
    repo = tmp_path / "gitrepo_undo_status"
    _init_git_repo(repo)
    svc = FakeServices(session_id="sess-undo-status", cwd=repo)
    with TestHost(plugin, services=svc) as host:
        rid = _plan_dispatch_submit_integrate(host, svc, repo, "sess-undo-status")
        store = swarm_store.get_store(svc)
        assert store.get_run(rid)["status"] == "completed"
        undone = host.call_tool("swarm_control", {"action": "undo", "run_id": rid})
        assert isinstance(undone, dict) and undone["ok"] is True
        assert store.get_run(rid)["status"] == "running"


def test_control_undo_preserves_stopped_run_status(tmp_path: Path) -> None:
    """Undo must not resurrect a deliberately stopped run: 'stopped' is terminal
    (resume refuses it), so a stopped+undone run stays 'stopped'."""
    repo = tmp_path / "gitrepo_undo_stopped"
    _init_git_repo(repo)
    svc = FakeServices(session_id="sess-undo-stopped", cwd=repo)
    with TestHost(plugin, services=svc) as host:
        rid = _plan_dispatch_submit_integrate(host, svc, repo, "sess-undo-stopped")
        store = swarm_store.get_store(svc)
        host.call_tool("swarm_control", {"action": "stop", "run_id": rid})
        assert store.get_run(rid)["status"] == "stopped"
        undone = host.call_tool("swarm_control", {"action": "undo", "run_id": rid})
        assert isinstance(undone, dict) and undone["ok"] is True
        assert store.get_run(rid)["status"] == "stopped"


def test_verifier_regressions_breaker_spin_cquoted_diff_and_services_forwarding(tmp_path: Path) -> None:
    import time

    # Defect 1: _breaker_from_row preserves updated_at for legacy cooldown expiry.
    legacy_cb = {
        "tripped": True,
        "category": "transient_capacity",
        "retry_after_s": 30.0,
        "retry_after_until": 0.0,
        "updated_at": time.time() - 120.0,
    }
    assert swarm_hooks._breaker_from_row(10, legacy_cb).is_blocking() == (False, 0.0)
    assert swarm_tools._breaker_from_row(10, legacy_cb).is_blocking() == (False, 0.0)

    # Defect 4: _parse_diff_git_paths preserves quotes so C-escaped octal paths decode properly.
    assert swarm_hooks._extract_target_paths(
        {"patch": 'diff --git "a/secrets\\056env" "b/secrets\\056env"\n'}
    ) == ["secrets.env"]

    # Defect 8a: _git_branch_exists passes _clean_git_env().
    captured_env: dict[str, Any] = {}

    def _fake_run(*args: Any, **kwargs: Any) -> Any:
        captured_env["env"] = kwargs.get("env")
        return SimpleNamespace(returncode=0)

    with patch.object(swarm_tools.subprocess, "run", side_effect=_fake_run):
        assert swarm_tools._git_branch_exists(tmp_path, "feature-x") is True
    assert captured_env["env"] == swarm_workspace._clean_git_env()

    # Defect 2 & 3: atomic expired-breaker clear via mutate_circuit_breaker & spin RMW via mutate_child_spin.
    class _SecretRedactor:
        def redact_secrets(self, text: str) -> str:
            return text.replace("CANARY_RAW_SECRET", "<sdk-redacted>")

    svc = FakeServices(session_id="sess-ver-reg", cwd=tmp_path)
    setattr(svc, "redactor", _SecretRedactor())
    with TestHost(plugin, services=svc) as host:
        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Verifier regression checks",
                "workspace_root": str(tmp_path),
                "packets": [{"worker_id": "w1", "goal": "Check"}],
            },
        )
        rid = plan["run_id"]
        store = swarm_store.get_store(svc)

        # Interleaved billing_or_auth trip inside mutate_circuit_breaker is NOT overwritten.
        store.save_circuit_breaker(
            rid,
            {
                "tripped": True,
                "category": "transient_capacity",
                "retry_after_s": 5.0,
                "retry_after_until": time.time() - 10.0,
                "adaptive_concurrency": 4,
            },
        )
        orig_mutate = store.mutate_circuit_breaker
        mutate_calls: list[str] = []

        def _spy_mutate(run_id: str, mutator: Any, *, services: Any = None) -> dict[str, Any]:
            mutate_calls.append(run_id)
            assert services is not None
            return orig_mutate(run_id, mutator, services=services)

        with patch.object(store, "mutate_circuit_breaker", side_effect=_spy_mutate):
            disp = host.call_tool("swarm_dispatch", {"run_id": rid, "provision_workspaces": False})
        assert isinstance(disp, dict) and disp["ok"] is True
        assert mutate_calls == [rid]

        # on_tool_finished routes child spin RMW through store.mutate_child_spin.
        store.record_child_started(
            child_session_id="child-spin-1",
            parent_session_id="sess-ver-reg",
            child_subagent_id="sub-1",
            role="worker",
            run_id=rid,
            worker_id="w1",
            packet_id="w1",
        )
        spin_calls: list[str] = []
        orig_spin = store.mutate_child_spin

        def _spy_spin(csid: str, mutator: Any) -> bool:
            spin_calls.append(csid)
            return orig_spin(csid, mutator)

        with patch.object(store, "mutate_child_spin", side_effect=_spy_spin):
            host.fire_hook(
                tool.finished,
                {
                    "session_id": "child-spin-1",
                    "tool_name": "read_file",
                    "args": {"path": "a.py"},
                    "result": "ok",
                },
            )
        assert spin_calls == ["child-spin-1"]

        # Defect 7: save_refusal_resolution & decide_outbox_items forward services=ctx.services.
        seen_svc: list[tuple[str, bool]] = []
        orig_rr = store.save_refusal_resolution
        orig_ob = store.decide_outbox_items

        def _spy_rr(run_id: str, resolution: Any, *, services: Any = None) -> bool:
            seen_svc.append(("rr", services is not None))
            return orig_rr(run_id, resolution, services=services)

        def _spy_ob(run_id: str, decision: str, *, item_ids: Any = None, note: str = "", services: Any = None) -> int:
            seen_svc.append(("ob", services is not None))
            return orig_ob(run_id, decision, item_ids=item_ids, note=note, services=services)

        with (
            patch.object(store, "save_refusal_resolution", side_effect=_spy_rr),
            patch.object(store, "decide_outbox_items", side_effect=_spy_ob),
        ):
            host.fire_hook(
                tool.finished,
                {
                    "session_id": "sess-ver-reg",
                    "tool_name": "delegate_task",
                    "args": {"tasks": [{"goal": f"[pkt:{store.get_packet(rid, 'w1')['packet_id']}] Check"}]},
                    "result": json.dumps({"status": "error", "error": "refused route", "refused": True}),
                },
            )
            host.call_tool("swarm_control", {"action": "approve_outbox", "run_id": rid, "reason": "ok"})
        assert ("rr", True) in seen_svc
        assert ("ob", True) in seen_svc
