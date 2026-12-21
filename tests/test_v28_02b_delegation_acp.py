"""Wave 28.2B — advanced-delegation reuse, ctx.llm micro-calls & optional ACP workers.

Covers the four contracts of this wave without touching the companion plugin or network:

* read ``delegation.backends.model_map`` / ``profile_routes`` (and the routing ledger) with
  zero secret exposure and zero competing ``DelegationProvider`` registration;
* bind role profiles / ``.swarm/project.yaml`` / ``hive_spawn`` to ``route`` or
  ``profile_route`` and apply that binding on ``spawn_step`` / ``child_turn``;
* register plugin auxiliary tasks and route one-shot micro-calls through
  ``ctx.llm.complete(task=...)``;
* wrap optional ``agent.acp_client`` as ``driver='acp'``, confined to the lane worktree,
  clamped to depth=1, and verified post-turn.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from _kit import PLUGIN_DIR, load

dc = load("_host.delegation_compat")
acp = load("_host.acp_worker")
host_adapter = load("_runner.host_adapter")
child_turn = load("_runner.child_turn")


ROUTE_CONFIG = {
    "delegation": {
        "backend": "model_map",
        "model": "parent-model",
        "provider": "parent-provider",
        "backends": {
            "model_map": {
                "default": "fast",
                "options": [
                    {
                        "name": "fast",
                        "description": "cheap and quick",
                        "provider": "openrouter",
                        "model": "fast-model",
                        "api_key": "sk-super-secret",
                        "reasoning_effort": "low",
                        "service_tier": "fast",
                    },
                    {
                        "name": "deep",
                        "description": "slow and careful",
                        "provider": "anthropic",
                        "model": "deep-model",
                        "reasoning_effort": "high",
                        "fallback_providers": [{"provider": "openai", "model": "backup"}],
                    },
                    {
                        "name": "local",
                        "description": "on-box",
                        "base_url": "http://127.0.0.1:8000/v1",
                        "model": "local-model",
                    },
                ],
            },
            "profile_routes": {
                "default": "work",
                "profiles": [
                    {"name": "work", "description": "work profile"},
                    {"name": "lab", "description": "lab profile"},
                ],
            },
        },
    }
}


class _FakeDelegationBackends:
    def __init__(self, rows):
        self.rows = rows
        self.calls = 0

    def list_backends(self):
        self.calls += 1
        return self.rows


class _FakeCtx:
    def __init__(self, *, config=None, backends=None):
        self._config = config or {}
        self.auxiliary_tasks: list[tuple[str, dict]] = []
        self.delegation_providers: list[object] = []
        self.rpcs: dict[str, object] = {}
        self.delegation_backends = _FakeDelegationBackends(
            backends
            if backends is not None
            else [
                {
                    "name": "model_map",
                    "label": "Model Map",
                    "description": "named routes",
                    "available": True,
                    "route_keys": ["daybreak"],
                },
                {
                    "name": "profile_routes",
                    "label": "Profile Routes",
                    "description": "run as profiles",
                    "available": True,
                    "route_keys": [],
                },
            ]
        )
        self.llm = _FakeLlm()

    def register_auxiliary_task(self, key, **kwargs):
        self.auxiliary_tasks.append((key, kwargs))

    def register_delegation_provider(self, provider):
        self.delegation_providers.append(provider)

    def register_rpc(self, name, fn):
        self.rpcs[name] = fn
        return lambda: None

    def get_config(self, key, default=None):
        return self._config.get(key, default)


class _Usage:
    input_tokens = 3
    output_tokens = 4
    total_tokens = 7
    cache_read_tokens = 0
    cache_write_tokens = 0
    cost_usd = 0.001


class _LlmResult:
    text = "canonical text"
    provider = "openrouter"
    model = "fast-model"
    agent_id = "default"
    usage = _Usage()
    audit = {"task": "hermes_swarm_canonicalizer"}


class _FakeLlm:
    def __init__(self, *, fail_with=None):
        self.calls: list[tuple[list[dict], dict]] = []
        self.fail_with = fail_with

    def complete(self, messages, **kwargs):
        self.calls.append((messages, kwargs))
        if self.fail_with is not None:
            raise self.fail_with
        return _LlmResult()


# ── delegation reading / resolution ─────────────────────────────────────────
def test_snapshot_reads_routes_profiles_and_never_exposes_secret_keys():
    ctx = _FakeCtx()
    snap = dc.delegation_snapshot(ctx, config=ROUTE_CONFIG)
    assert snap["ok"] is True and snap["active_backend"] == "model_map"
    names = [r["name"] for r in snap["model_map"]["options"]]
    assert names == ["fast", "deep", "local"]
    fast = snap["model_map"]["options"][0]
    assert fast["provider"] == "openrouter" and fast["model"] == "fast-model"
    assert fast.get("has_api_key") is True
    assert "api_key" not in fast and "sk-super-secret" not in json.dumps(snap)
    assert [p["name"] for p in snap["profile_routes"]["profiles"]] == ["work", "lab"]
    assert snap["delegation_config_command"] == "hermes delegation config"
    assert ctx.delegation_backends.calls >= 1  # ctx.delegation_backends is the preferred read
    assert ctx.delegation_providers == []  # never registers a competing provider


def test_route_resolution_supports_fast_deep_local_and_refuses_unknown():
    fast = dc.resolve_route("fast", config=ROUTE_CONFIG)
    deep = dc.resolve_route("deep", config=ROUTE_CONFIG)
    local = dc.resolve_route("local", config=ROUTE_CONFIG)
    assert fast["ok"] and fast["model"] == "fast-model" and fast["provider"] == "openrouter"
    assert fast["reasoning_effort"] == "low" and fast["service_tier"] == "fast"
    assert fast["has_api_key"] is True and "api_key" not in fast
    assert deep["ok"] and deep["fallback_providers"] == [{"provider": "openai", "model": "backup"}]
    assert local["ok"] and local["base_url"] == "http://127.0.0.1:8000/v1" and local["provider"] is None
    # Internal builders can ask for the credential explicitly, but public reads never expose it.
    internal = dc.resolve_route("fast", config=ROUTE_CONFIG, include_secrets=True)
    assert internal["api_key"] == "sk-super-secret"
    bad = dc.resolve_route("missing", config=ROUTE_CONFIG)
    assert bad["ok"] is False and "missing" in bad["error"]
    assert bad["available_routes"] == ["fast", "deep", "local"]


def test_profile_route_and_project_role_bindings_resolve(tmp_path):
    (tmp_path / ".swarm" / "roles").mkdir(parents=True)
    (tmp_path / ".swarm" / "roles" / "coder.md").write_text(
        "---\nroute: deep\n---\n# Coder role\n", encoding="utf-8"
    )
    (tmp_path / ".swarm" / "project.yaml").write_text(
        "route: fast\nroles:\n  verifier:\n    profile_route: work\n  analyst: local\n",
        encoding="utf-8",
    )
    # Role file wins for coder.
    coder = dc.resolve_seat_binding(
        role_profile="coder", project_root=str(tmp_path), config=ROUTE_CONFIG
    )
    assert coder["ok"] and coder["kind"] == "route" and coder["route"] == "deep"
    assert coder["source"] == "role_profile:coder"
    # Project role map wins for verifier (profile route).
    verifier = dc.resolve_seat_binding(
        role_profile="verifier", project_root=str(tmp_path), config=ROUTE_CONFIG
    )
    assert verifier["ok"] and verifier["kind"] == "profile_route"
    assert verifier["profile_route"] == "work" and verifier["profile_home"]
    assert verifier["source"] == "project.roles.verifier"
    # String shorthand in the project role map is a route name.
    analyst = dc.resolve_seat_binding(
        role_profile="analyst", project_root=str(tmp_path), config=ROUTE_CONFIG
    )
    assert analyst["ok"] and analyst["route"] == "local"
    # A project-level default route applies to roles without their own entry.
    defaulted = dc.resolve_seat_binding(
        role_profile="documenter", project_root=str(tmp_path), config=ROUTE_CONFIG
    )
    assert defaulted["ok"] and defaulted["route"] == "fast" and defaulted["source"] == "project.route"
    # No binding at all (no project config / no role mention) stays a plain inherited seat.
    none = dc.resolve_seat_binding(role_profile="documenter", config=ROUTE_CONFIG)
    assert none["kind"] == "none"
    # Unknown profile route is refused, never silently ignored.
    bad = dc.resolve_profile_route("nope", config=ROUTE_CONFIG)
    assert bad["ok"] is False and bad["available_profiles"] == ["work", "lab"]


def test_routing_ledger_is_read_when_present_redacted_and_bad_lines_skipped(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    ledger = tmp_path / "plugin-data" / "advanced-delegation" / "routing-ledger.jsonl"
    ledger.parent.mkdir(parents=True)
    ledger.write_text(
        "\n".join(
            [
                json.dumps({"ts": 1, "route": "fast", "api_key": "sk-raw", "token": "tok"}),
                "this is not json",
                json.dumps({"ts": 2, "route": "deep", "provider": "anthropic"}),
            ]
        ),
        encoding="utf-8",
    )
    assert dc.routing_ledger_path() == ledger
    rows = dc.read_routing_ledger(10)
    assert [r["route"] for r in rows] == ["fast", "deep"]
    assert rows[0]["api_key"] == "«redacted»" and rows[0]["token"] == "«redacted»"
    assert dc.read_routing_ledger(1)[-1]["route"] == "deep"
    # Missing ledger is simply empty (no exception, no file created).
    other = tmp_path / "nothing" / "routing-ledger.jsonl"
    assert dc.read_routing_ledger(10, path=other) == []


def test_format_routes_text_is_read_only_and_points_to_hermes_delegation_config():
    snap = dc.active_routes_snapshot(config=ROUTE_CONFIG)
    text = dc.format_routes_text(snapshot=snap)
    assert "fast" in text and "deep" in text and "local" in text
    assert "work" in text and "profile routes" in text
    assert "hermes delegation config" in text
    assert "sk-super-secret" not in text


# ── hive_spawn route/profile_route binding ───────────────────────────────────
def test_hive_spawn_route_binding_writes_packet_and_applies_spawn_overrides(tmp_path, monkeypatch):
    bus = load("bus")
    conn = bus.connect(str(tmp_path / "swarm.db"))
    try:
        sc = bus.scope_open(
            conn,
            root_swarm_id="sw-28b",
            owner_session="primary",
            tier="B",
            vision_anchor="route binding",
            scope_id="sw-28b",
        )
        sid = sc["scope_id"]
        step_id = bus.step_create(
            conn,
            sid,
            name="api",
            role_profile="coder",
            work_packet={"objective": "build it", "project_root": str(tmp_path)},
        )
        monkeypatch.setattr(dc, "load_host_config", lambda: ROUTE_CONFIG)
        seen: dict = {}

        def _fake_spawn_step(ctx, conn_, scope_id, step_id_, **overrides):
            seen["overrides"] = dict(overrides)
            row = conn_.execute(
                "SELECT work_packet_json FROM steps WHERE scope_id=? AND step_id=?",
                (scope_id, step_id_),
            ).fetchone()
            seen["packet"] = json.loads(row[0])
            return {"ok": True, "spawned": True}

        wrapped_step = dc.wrap_spawn_step(_fake_spawn_step)

        def _fake_hive_spawn(args=None, session_id="", task_id="", **kwargs):
            return wrapped_step(kwargs.get("ctx"), conn, sid, step_id)

        wrapped_spawn = dc.wrap_hive_spawn(_fake_hive_spawn)
        result = wrapped_spawn(
            {"name": "api", "role": "coder", "brief": "build it", "route": "fast"},
            session_id="primary",
            ctx=object(),
        )
        assert result["ok"] is True
        assert seen["overrides"]["model"] == "fast-model"
        assert seen["overrides"]["provider"] == "openrouter"
        assert seen["overrides"]["service_tier"] == "fast"
        assert seen["overrides"]["reasoning_effort"] == "low"
        assert seen["packet"]["route"] == "fast"
        assert seen["packet"]["route_kind"] == "route"
        assert seen["packet"]["route_model"] == "fast-model"
        assert "api_key" not in seen["packet"]

        # profile_route binding resolves the profile's model/provider from its config.
        profile_dir = tmp_path / "profiles" / "work"
        profile_dir.mkdir(parents=True)
        (profile_dir / "config.yaml").write_text(
            "model:\n  default: work-model\n  provider: work-provider\n", encoding="utf-8"
        )
        monkeypatch.setenv("HERMES_HOME", str(tmp_path))
        seen.clear()
        result2 = wrapped_spawn(
            {"name": "api", "role": "coder", "brief": "again", "profile_route": "work"},
            session_id="primary",
            ctx=object(),
        )
        assert result2["ok"] is True
        assert seen["packet"]["profile_route"] == "work"
        assert seen["overrides"]["model"] == "work-model"
        assert seen["overrides"]["provider"] == "work-provider"
    finally:
        conn.close()


def test_batch_hive_spawn_propagates_shared_route_and_bridge_is_idempotent():
    import types

    captured = {}

    def _orig_batch(args=None, session_id="", task_id="", **kwargs):
        captured["args"] = args
        return "{}"

    wrapped = dc.wrap_hive_spawn(_orig_batch)
    wrapped(
        {"workers": [{"name": "a", "role": "coder", "brief": "x"}], "route": "fast"},
        session_id="primary",
    )
    assert captured["args"]["workers"][0]["route"] == "fast"
    assert dc.wrap_hive_spawn(wrapped) is wrapped  # idempotent

    tools_mod = types.SimpleNamespace(hive_spawn=_orig_batch)
    ld_mod = types.SimpleNamespace(spawn_step=lambda *a, **k: {})
    first = dc.install_spawn_bridge(tools_module=tools_mod, loop_driver_module=ld_mod, collab_module=None)
    second = dc.install_spawn_bridge(tools_module=tools_mod, loop_driver_module=ld_mod, collab_module=None)
    assert first["hive_spawn"] and first["spawn_step"]
    assert second["hive_spawn"] and second["spawn_step"]
    assert getattr(tools_mod.hive_spawn, "_hsw_route_bridge", False)


def test_child_turn_route_kwargs_apply_only_fields_the_builder_accepts(tmp_path):
    def _builder(
        goal,
        model=None,
        parent_agent=None,
        override_provider=None,
        override_base_url=None,
        override_api_key=None,
        override_api_mode=None,
        override_request_overrides=None,
        routing_cfg=None,
        override_reasoning_effort=None,
        override_service_tier=None,
        profile_home=None,
    ):
        return None

    binding = dc.resolve_route("fast", config=ROUTE_CONFIG, include_secrets=True)
    binding["base_url"] = "http://127.0.0.1:9/v1"
    binding["api_mode"] = "chat_completions"
    out = child_turn._apply_route_child_kwargs({"goal": "g", "model": "fast-model"}, _builder, binding)
    assert out["override_base_url"] == "http://127.0.0.1:9/v1"
    assert out["override_api_key"] == "sk-super-secret"
    assert out["override_api_mode"] == "chat_completions"
    assert out["override_reasoning_effort"] == "low"
    assert out["override_service_tier"] == "fast"

    profile_out = child_turn._apply_route_child_kwargs(
        {"goal": "g"},
        _builder,
        {"ok": True, "kind": "profile_route", "profile_home": str(tmp_path)},
    )
    assert profile_out["profile_home"] == tmp_path

    def _narrow_builder(goal, model=None, parent_agent=None):
        return None

    narrow = child_turn._apply_route_child_kwargs({"goal": "g"}, _narrow_builder, binding)
    assert narrow == {"goal": "g"}  # unsupported route kwargs are filtered, never TypeError


def test_child_turn_resolves_packet_route_driver_binding(tmp_path, monkeypatch):
    bus = load("bus")
    conn = bus.connect(str(tmp_path / "child-turn.db"))
    try:
        sc = bus.scope_open(
            conn,
            root_swarm_id="sw-28b-ct",
            owner_session="primary",
            tier="B",
            vision_anchor="child turn binding",
            scope_id="sw-28b-ct",
            loop_spec={"project_root": str(tmp_path)},
        )
        sid = sc["scope_id"]
        step_id = bus.step_create(
            conn,
            sid,
            name="api",
            role_profile="coder",
            work_packet={
                "objective": "build",
                "project_root": str(tmp_path),
                "worktree_path": str(tmp_path),
                "route": "fast",
                "driver": "acp",
            },
        )
        conn.execute(
            "UPDATE steps SET child_session=? WHERE scope_id=? AND step_id=?",
            ("worker-1", sid, step_id),
        )
        conn.commit()
        monkeypatch.setattr(dc, "load_host_config", lambda: ROUTE_CONFIG)
        ctx = _FakeCtx()
        binding, step_row, packet = child_turn._resolve_turn_seat_binding(
            ctx,
            conn,
            sid,
            "worker-1",
            {"role_profile": "coder", "worktree_path": str(tmp_path)},
            sc,
        )
        assert binding["ok"] and binding["kind"] == "route"
        assert binding["route"] == "fast" and binding["model"] == "fast-model"
        assert binding["driver"] == "acp"
        assert step_row["step_id"] == step_id and packet["route"] == "fast"
    finally:
        conn.close()


# ── auxiliary tasks + ctx.llm micro-calls ───────────────────────────────────
def test_auxiliary_tasks_register_once_and_micro_call_routes_through_ctx_llm():
    ctx = _FakeCtx()
    first = acp.register_auxiliary_tasks(ctx)
    second = acp.register_auxiliary_tasks(ctx)
    keys = [k for k, _ in ctx.auxiliary_tasks]
    assert keys == [
        "hermes_swarm_steward",
        "hermes_swarm_canonicalizer",
        "hermes_swarm_utterance_classifier",
    ]
    assert first["ok"] and len(first["registered"]) == 3
    assert second["skipped"] == keys and second["registered"] == []
    assert ctx.delegation_providers == []  # no competing DelegationProvider

    out = acp.canonicalize(ctx, "  normalize this  ", system="be terse", max_tokens=42, timeout=5)
    assert out["ok"] is True and out["text"] == "canonical text"
    assert out["task"] == "hermes_swarm_canonicalizer"
    assert out["provider"] == "openrouter" and out["model"] == "fast-model"
    messages, kwargs = ctx.llm.calls[-1]
    assert messages[0] == {"role": "system", "content": "be terse"}
    assert messages[1] == {"role": "user", "content": "  normalize this  "}
    assert kwargs["task"] == "hermes_swarm_canonicalizer"
    assert kwargs["max_tokens"] == 42 and kwargs["timeout"] == 5.0

    # Different aliases route to their registered slots.
    assert acp.classify_utterance(ctx, "build a page")["task"] == "hermes_swarm_utterance_classifier"
    assert acp.steward_check(ctx, "check hygiene")["task"] == "hermes_swarm_steward"
    assert acp.resolve_task_key("unknown") == ""


def test_micro_call_degrades_on_trust_denial_and_missing_llm():
    denied = _FakeCtx()
    denied.llm = _FakeLlm(fail_with=PermissionError("routing denied"))
    out = acp.complete_micro(denied, "hello", task="steward")
    assert out["ok"] is False and out["error_code"] == "trust_denied"
    assert out["task"] == "hermes_swarm_steward"

    class _NoLlm:
        pass

    none = _NoLlm()
    res = acp.complete_micro(none, "hello", task="canonicalizer")
    assert res["ok"] is False and res["error_code"] == "llm_unavailable"
    bad = acp.complete_micro(denied, "hello", task="not_a_task")
    assert bad["ok"] is False and bad["error_code"] == "unknown_task"


# ── optional ACP seat driver ────────────────────────────────────────────────
class _FakeACPClient:
    last = None

    def __init__(self, **kwargs):
        self.init_kwargs = dict(kwargs)
        self.cwd = kwargs.get("acp_cwd") or kwargs.get("cwd")
        self.closed = False
        self.calls: list[dict] = []
        self.chat = SimpleNamespace(
            completions=SimpleNamespace(create=self._create)
        )
        _FakeACPClient.last = self

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        if self.cwd:
            (Path(self.cwd) / "acp_marker.txt").write_text("ok", encoding="utf-8")
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content="acp turn done", tool_calls=None, reasoning=None)
                )
            ],
            model=kwargs.get("model") or "acp-default",
        )

    def close(self):
        self.closed = True


def _acceptance_cmd(expected: str = "ok") -> str:
    code = (
        "import pathlib,sys; "
        f"sys.exit(0 if pathlib.Path('acp_marker.txt').read_text().strip()=={expected!r} else 3)"
    )
    return f'"{sys.executable}" -c "{code}"'


def test_acp_seat_is_confined_to_lane_worktree_clamped_to_depth_one_and_verified(tmp_path):
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    project_root = tmp_path / "project"
    project_root.mkdir()
    ctx = _FakeCtx()
    factory_calls: list[dict] = []

    def _factory(**kwargs):
        factory_calls.append(kwargs)
        return _FakeACPClient(**kwargs)

    result = acp.run_acp_seat(
        ctx,
        scope_id="sw-28b",
        child_session="worker-1",
        member={"worktree_path": str(worktree), "role_profile": "coder", "goal": "implement"},
        packet={"acceptance_cmd": _acceptance_cmd("ok")},
        prompt="do the task",
        depth=7,
        client_factory=_factory,
        config={"command": "fake-acp", "args": ["--acp"]},
        timeout=20,
    )
    assert result["ok"] is True, result
    assert result["driver"] == "acp"
    assert Path(result["cwd"]) == worktree.resolve()
    assert result["depth"] == 1 and result["depth_clamped"] is True
    assert result["verification"]["ok"] is True and result["verification"]["kind"] == "command"
    assert factory_calls[0]["cwd"] == str(worktree.resolve())
    client = _FakeACPClient.last
    assert client is not None and client.closed is True
    assert Path(client.cwd) == worktree.resolve()
    assert client.calls[0]["messages"][-1]["content"] == "do the task"
    # The worktree is the cwd; nothing was created at the project root.
    assert (worktree / "acp_marker.txt").is_file()
    assert not (project_root / "acp_marker.txt").exists()


def test_acp_seat_refuses_missing_worktree_and_failed_post_turn_verifier(tmp_path):
    project_root = tmp_path / "project"
    project_root.mkdir()
    ctx = _FakeCtx()
    _FakeACPClient.last = None
    refused = acp.run_acp_seat(
        ctx,
        scope_id="sw-28b",
        child_session="worker-2",
        member={"worktree_path": "", "goal": "no worktree"},
        packet={"project_root": str(project_root)},
        prompt="do it",
        client_factory=lambda **kw: _FakeACPClient(**kw),
    )
    assert refused["ok"] is False and refused["error_code"] == "acp_cwd_required"
    assert _FakeACPClient.last is None

    worktree = tmp_path / "worktree-bad"
    worktree.mkdir()
    failed = acp.run_acp_seat(
        ctx,
        scope_id="sw-28b",
        child_session="worker-3",
        member={"worktree_path": str(worktree), "goal": "wrong marker"},
        packet={"acceptance_cmd": _acceptance_cmd("never")},
        prompt="do it",
        client_factory=lambda **kw: _FakeACPClient(**kw),
        config={"command": "fake-acp"},
    )
    assert failed["ok"] is False
    assert failed["error_code"] == "verifier_failed"
    assert failed["verification"]["ok"] is False

    # A verifier callback is also honoured and can substitute for an acceptance cmd.
    ok_cb = acp.post_turn_verifier_check(
        cwd=worktree,
        acceptance_cmd="",
        result_text="done",
        verifier=lambda ctx_: {"ok": ctx_["result_text"] == "done", "seen_cwd": ctx_["cwd"]},
    )
    assert ok_cb["ok"] is True and ok_cb["seen_cwd"] == str(worktree.resolve())
    # No cmd / verifier still records a worktree confinement check.
    deferred = acp.post_turn_verifier_check(cwd=worktree)
    assert deferred["ok"] is True and deferred["kind"] == "worktree_confinement"
    assert deferred["deferred_to_verifier"] is True


def test_make_acp_client_uses_lane_cwd_and_host_adapter_optional_seams(monkeypatch):
    import types

    worktree = Path(__file__).resolve().parent / ".acp-test-cwd"
    # Use tmp_path-independent existing directory: plugin dir exists.
    cwd = PLUGIN_DIR
    calls = {}

    class _Client:
        def __init__(self, **kwargs):
            calls.update(kwargs)

    client = acp.make_acp_client(cwd, command="fake", args=["--acp"], client_class=_Client)
    assert isinstance(client, _Client)
    assert Path(calls["acp_cwd"]) == Path(cwd).resolve()
    assert calls["acp_command"] == "fake" and calls["acp_args"] == ["--acp"]

    adapter = host_adapter.host_adapter()
    assert adapter.delegation is not None and adapter.acp_client is not None
    assert adapter.plugin_llm is not None
    # Existing five-interface contract is untouched.
    assert {s.name for s in adapter.seams()} == {
        "child_runner",
        "session_persistence",
        "tool_registry",
        "daemon_executor",
        "event_sink",
    }
    # A fake host module resolves through the new optional seams.
    fake = types.ModuleType("agent.acp_client")
    fake.ACPClient = _Client
    monkeypatch.setitem(sys.modules, "agent.acp_client", fake)
    host_adapter.reset_for_tests()
    assert host_adapter.host_adapter().acp_client.available() is True
    assert host_adapter.host_adapter().acp_client.client_class() is _Client
    host_adapter.reset_for_tests()


# ── commands + Cockpit settings surface ─────────────────────────────────────
def test_commands_register_services_and_render_readonly_routes(monkeypatch):
    commands = load("commands")
    ctx = _FakeCtx()
    monkeypatch.setattr(dc, "load_host_config", lambda: ROUTE_CONFIG)
    handler = commands._make_swarm_launch_handler(ctx)
    keys = [k for k, _ in ctx.auxiliary_tasks]
    assert keys == [
        "hermes_swarm_steward",
        "hermes_swarm_canonicalizer",
        "hermes_swarm_utterance_classifier",
    ]
    assert ctx.delegation_providers == []
    assert "delegation_routes" in ctx.rpcs
    rpc_snapshot = ctx.rpcs["delegation_routes"]({}, session_id="primary")
    assert rpc_snapshot["model_map"]["options"][0]["name"] == "fast"
    assert "sk-super-secret" not in json.dumps(rpc_snapshot)
    text = handler("routes", session_id="primary")
    assert "fast" in text and "deep" in text and "work" in text
    assert "hermes delegation config" in text


def test_desktop_settings_declares_readonly_delegation_routes_and_rebuilt_bundle():
    src = (PLUGIN_DIR / "desktop-src" / "src" / "13b-settings.js").read_text(encoding="utf-8")
    i18n_src = (PLUGIN_DIR / "desktop-src" / "src" / "13-i18n.js").read_text(encoding="utf-8")
    bundle = (PLUGIN_DIR / "desktop" / "plugin.js").read_text(encoding="utf-8")
    for body in (src, bundle):
        assert "hermes delegation config" in body
        assert "data-hsw-delegation-routes" in body
        assert "data-hsw-delegation-command" in body
        assert "normalizeDelegationRoutes" in body
        assert "settings.delegationTitle" in body or "Advanced Delegation Routes (read-only)" in body
        assert "plugin.hermes-swarm.delegation_routes" in body
    assert "Advanced Delegation Routes (read-only)" in i18n_src
    assert "Advanced Delegation Routes (read-only)" in bundle
    # Only a boolean may survive normalization — never the raw key value.
    assert "hasKey: Boolean(entry.api_key || entry.has_api_key)" in src
    assert "hasKey: Boolean(entry.api_key || entry.has_api_key)" in bundle


def test_register_never_adds_competing_delegation_provider_by_default(tmp_path, monkeypatch):
    """Wave 28.2B: advanced-delegation owns delegation routing; the legacy provider is opt-in."""
    import types

    init = load("__init__")
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))

    # Make ``agent.delegation_provider`` importable so the legacy path would have fired.
    class _DelegationProvider:
        def settings(self, config):
            return {}

    fake_mod = types.ModuleType("agent.delegation_provider")
    fake_mod.DelegationProvider = _DelegationProvider
    fake_mod.ROUTE_KEYS = ("model", "provider", "reasoning_effort", "service_tier")
    monkeypatch.setitem(sys.modules, "agent", types.ModuleType("agent"))
    monkeypatch.setitem(sys.modules, "agent.delegation_provider", fake_mod)

    class _Ctx:
        def __init__(self, config=None):
            self.config = dict(config or {})
            self.delegation_providers = []
            self.tools = []
            self.hooks = {}
            self.commands = {}
            self.skills = {}
            self.prompt_sections = {}

        def get_config(self, key, default=None):
            return self.config.get(key, default)

        def session_cwd(self):
            return str(tmp_path)

        def register_tool(self, **kwargs):
            self.tools.append(kwargs)

        def register_hook(self, name, fn):
            self.hooks[name] = fn

        def register_command(self, name, fn, **kwargs):
            self.commands[name] = fn

        def register_skill(self, name, path, **kwargs):
            self.skills[name] = path

        def register_system_prompt_section(self, name, fn, **kwargs):
            self.prompt_sections[name] = fn

        def register_delegation_provider(self, provider):
            self.delegation_providers.append(provider)

        def on_unload(self, fn):
            pass

    default_ctx = _Ctx()
    init.register(default_ctx)
    assert default_ctx.delegation_providers == []

    optin_ctx = _Ctx({"delegation_provider_opt_in": True})
    init.register(optin_ctx)
    assert len(optin_ctx.delegation_providers) == 1
    assert optin_ctx.delegation_providers[0].name == "hermes-swarm"
