"""Row 19 — companion delegation routes, ctx.llm micro-calls and worktree-clamped ACP seats."""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path
from types import SimpleNamespace

from _kit import load

from ..harness import bus, git, loop_driver, tools, write_text
from .base import Case, Scenario, as_json

dc = load("_host.delegation_compat")
acp = load("_host.acp_worker")
host_adapter = load("_runner.host_adapter")
commands = load("commands")

NUMBER = 19
TITLE = "advanced-delegation routes and profile routes are reused read-only, micro-calls ride ctx.llm, and the ACP seat stays clamped to the lane worktree"
ROW = (
    "Wave 28.2 companion delegation and ACP: fast/deep/local & profile_routes reuse, zero "
    "DelegationProvider collision, ctx.llm micro-calls, worktree-clamped agent.acp_client"
)
KIND = "git"
PROFILE = "P5"

SECRET_VALUE = "route-secret-value"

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
                        "provider": "provider-fast",
                        "model": "fast-model",
                        "api_key": SECRET_VALUE,
                        "reasoning_effort": "low",
                        "service_tier": "fast",
                    },
                    {
                        "name": "deep",
                        "description": "slow and careful",
                        "provider": "provider-deep",
                        "model": "deep-model",
                        "reasoning_effort": "high",
                        "fallback_providers": [{"provider": "provider-backup", "model": "backup-model"}],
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

AUXILIARY_KEYS = [
    "hermes_swarm_steward",
    "hermes_swarm_canonicalizer",
    "hermes_swarm_utterance_classifier",
]


class _FakeLlmResult:
    text = "canonical text"
    provider = "provider-fast"
    model = "fast-model"
    agent_id = "default"
    usage = SimpleNamespace(
        input_tokens=3,
        output_tokens=4,
        total_tokens=7,
        cache_read_tokens=0,
        cache_write_tokens=0,
        cost_usd=0.001,
    )
    audit = {"task": "hermes_swarm_canonicalizer"}


class _FakeLlm:
    def __init__(self, fail_with=None) -> None:
        self.calls: list[tuple[list[dict], dict]] = []
        self.fail_with = fail_with

    def complete(self, messages, **kwargs):
        self.calls.append((messages, kwargs))
        if self.fail_with is not None:
            raise self.fail_with
        return _FakeLlmResult()


class _FakeACPClient:
    last = None

    def __init__(self, **kwargs) -> None:
        self.init_kwargs = dict(kwargs)
        self.cwd = kwargs.get("acp_cwd") or kwargs.get("cwd")
        self.closed = False
        self.calls: list[dict] = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))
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

    def close(self) -> None:
        self.closed = True


def _acceptance_cmd(marker: str = "ok") -> str:
    code = (
        "import pathlib,sys; "
        f"sys.exit(0 if pathlib.Path('acp_marker.txt').read_text().strip()=={marker!r} else 3)"
    )
    return f'"{sys.executable}" -c "{code}"'


def run(room, case: Case) -> None:
    write_text(room.project, "app.py", "value = 1\n")
    write_text(room.project, "README.md", "# companion routes\n")
    write_text(room.project, ".swarm/roles/coder.md", "---\nroute: deep\n---\n# Coder role\n")
    write_text(
        room.project,
        ".swarm/project.yaml",
        "route: fast\nroles:\n  verifier:\n    profile_route: work\n  analyst: local\n",
    )
    profile_home = room.home / "profiles" / "work"
    profile_home.mkdir(parents=True, exist_ok=True)
    (profile_home / "config.yaml").write_text(
        "model:\n  default: work-model\n  provider: work-provider\n",
        encoding="utf-8",
    )
    git(room.project, "add", "-A")
    git(room.project, "commit", "-q", "-m", "base")

    payload = room.launch(
        "Set app.py value to 2 and document the change",
        paths=["app.py", "README.md"],
        profile="P5",
    )
    case.profile = str((payload.get("profile") or {}).get("profile") or "P5")

    # The plugin's own registration installed the route bridge without touching Hermes core.
    case.check(
        "plugin_registration_installs_route_bridge",
        bool(getattr(tools.hive_spawn, "_hsw_route_bridge", False))
        and bool(getattr(loop_driver.spawn_step, "_hsw_route_bridge", False)),
        as_json(
            {
                "hive_spawn": bool(getattr(tools.hive_spawn, "_hsw_route_bridge", False)),
                "spawn_step": bool(getattr(loop_driver.spawn_step, "_hsw_route_bridge", False)),
            }
        ),
    )

    # ── read-only advanced-delegation snapshot: fast/deep/local + profile_routes ──
    snap = dc.delegation_snapshot(room.ctx, config=ROUTE_CONFIG)
    options = list(((snap.get("model_map") or {}).get("options") or []))
    case.check(
        "snapshot_lists_fast_deep_local_routes",
        bool(snap.get("ok"))
        and snap.get("active_backend") == "model_map"
        and [str(o.get("name") or "") for o in options] == ["fast", "deep", "local"],
        as_json({"ok": snap.get("ok"), "backend": snap.get("active_backend"), "routes": [o.get("name") for o in options]})[:300],
    )
    profiles = list(((snap.get("profile_routes") or {}).get("profiles") or []))
    case.check(
        "snapshot_lists_profile_routes",
        [str(p.get("name") or "") for p in profiles] == ["work", "lab"]
        and snap.get("delegation_config_command") == "hermes delegation config",
        as_json({"profiles": [p.get("name") for p in profiles], "command": snap.get("delegation_config_command")})[:300],
    )
    fast_entry = options[0] if options else {}
    snapshot_text = json.dumps(snap, sort_keys=True, default=str)
    case.check(
        "snapshot_never_exposes_secret_values",
        fast_entry.get("has_api_key") is True
        and "api_key" not in fast_entry
        and SECRET_VALUE not in snapshot_text,
        as_json({k: fast_entry.get(k) for k in ("name", "provider", "model", "has_api_key")})[:300],
    )

    fast = dc.resolve_route("fast", config=ROUTE_CONFIG)
    deep = dc.resolve_route("deep", config=ROUTE_CONFIG)
    local = dc.resolve_route("local", config=ROUTE_CONFIG)
    case.check(
        "fast_route_resolves_model_provider_effort_and_tier",
        bool(fast.get("ok"))
        and fast.get("model") == "fast-model"
        and fast.get("provider") == "provider-fast"
        and fast.get("reasoning_effort") == "low"
        and fast.get("service_tier") == "fast"
        and fast.get("has_api_key") is True
        and "api_key" not in fast,
        as_json({k: fast.get(k) for k in ("ok", "model", "provider", "reasoning_effort", "service_tier", "has_api_key")})[:300],
    )
    case.check(
        "deep_route_keeps_fallback_providers",
        bool(deep.get("ok"))
        and deep.get("model") == "deep-model"
        and deep.get("fallback_providers") == [{"provider": "provider-backup", "model": "backup-model"}],
        as_json({k: deep.get(k) for k in ("ok", "model", "fallback_providers")})[:300],
    )
    case.check(
        "local_route_uses_base_url_without_provider",
        bool(local.get("ok"))
        and local.get("base_url") == "http://127.0.0.1:8000/v1"
        and local.get("model") == "local-model"
        and local.get("provider") is None,
        as_json({k: local.get(k) for k in ("ok", "base_url", "model", "provider")})[:300],
    )
    bad_route = dc.resolve_route("missing", config=ROUTE_CONFIG)
    case.check(
        "unknown_route_is_refused_with_available_list",
        bad_route.get("ok") is False
        and bad_route.get("available_routes") == ["fast", "deep", "local"],
        as_json({k: bad_route.get(k) for k in ("ok", "error", "available_routes")})[:300],
    )

    profile_work = dc.resolve_profile_route("work", config=ROUTE_CONFIG)
    bad_profile = dc.resolve_profile_route("nope", config=ROUTE_CONFIG)
    case.check(
        "profile_route_work_resolves_profile_home_model_and_provider",
        bool(profile_work.get("ok"))
        and profile_work.get("profile_route") == "work"
        and Path(str(profile_work.get("profile_home") or "")) == profile_home
        and profile_work.get("model") == "work-model"
        and profile_work.get("provider") == "work-provider",
        as_json({k: profile_work.get(k) for k in ("ok", "kind", "profile_route", "profile_home", "model", "provider")})[:300],
    )
    case.check(
        "unknown_profile_route_is_refused",
        bad_profile.get("ok") is False and bad_profile.get("available_profiles") == ["work", "lab"],
        as_json({k: bad_profile.get(k) for k in ("ok", "available_profiles")})[:200],
    )

    coder_binding = dc.resolve_seat_binding(
        role_profile="coder", project_root=str(room.project), config=ROUTE_CONFIG
    )
    verifier_binding = dc.resolve_seat_binding(
        role_profile="verifier", project_root=str(room.project), config=ROUTE_CONFIG
    )
    case.check(
        "role_file_binds_coder_to_deep_route",
        bool(coder_binding.get("ok"))
        and coder_binding.get("kind") == "route"
        and coder_binding.get("route") == "deep"
        and coder_binding.get("source") == "role_profile:coder",
        as_json({k: coder_binding.get(k) for k in ("ok", "kind", "route", "source")})[:300],
    )
    case.check(
        "project_role_map_binds_verifier_to_work_profile_route",
        bool(verifier_binding.get("ok"))
        and verifier_binding.get("kind") == "profile_route"
        and verifier_binding.get("profile_route") == "work"
        and bool(verifier_binding.get("profile_home"))
        and verifier_binding.get("source") == "project.roles.verifier",
        as_json({k: verifier_binding.get(k) for k in ("ok", "kind", "profile_route", "source")})[:300],
    )

    routes_text = dc.format_routes_text(snapshot=snap)
    case.check(
        "routes_text_is_read_only_and_points_to_host_config",
        all(tok in routes_text for tok in ("fast", "deep", "local", "work", "profile routes", "hermes delegation config"))
        and SECRET_VALUE not in routes_text,
        routes_text[:400],
    )

    # ── auxiliary tasks + ctx.llm micro-calls, with zero DelegationProvider collision ──
    aux: list[tuple[str, dict]] = []
    providers: list[object] = []
    sentinel = object()
    saved_attrs = {
        name: getattr(room.ctx, name, sentinel)
        for name in ("register_auxiliary_task", "register_delegation_provider", "llm")
    }
    room.ctx.register_auxiliary_task = lambda key, **kw: aux.append((key, kw))  # type: ignore[attr-defined]
    room.ctx.register_delegation_provider = lambda provider: providers.append(provider)  # type: ignore[attr-defined]
    room.ctx.llm = _FakeLlm()  # type: ignore[attr-defined]
    acp.reset_for_tests()
    try:
        first_reg = acp.register_auxiliary_tasks(room.ctx)
        second_reg = acp.register_auxiliary_tasks(room.ctx)
        case.check(
            "auxiliary_tasks_register_once",
            bool(first_reg.get("ok"))
            and [k for k, _kw in aux] == AUXILIARY_KEYS
            and first_reg.get("registered") == AUXILIARY_KEYS,
            as_json({"registered": first_reg.get("registered"), "keys": [k for k, _kw in aux]})[:300],
        )
        case.check(
            "auxiliary_tasks_second_call_is_idempotent",
            second_reg.get("registered") == [] and second_reg.get("skipped") == AUXILIARY_KEYS,
            as_json({"registered": second_reg.get("registered"), "skipped": second_reg.get("skipped")})[:300],
        )

        out = acp.canonicalize(room.ctx, "  normalize this  ", system="be terse", max_tokens=42, timeout=5)
        case.check(
            "micro_call_routes_through_ctx_llm",
            bool(out.get("ok"))
            and out.get("text") == "canonical text"
            and out.get("task") == "hermes_swarm_canonicalizer"
            and out.get("source") == "ctx.llm.complete"
            and out.get("provider") == "provider-fast"
            and out.get("model") == "fast-model",
            as_json({k: out.get(k) for k in ("ok", "task", "text", "source", "provider", "model")})[:300],
        )
        messages, kwargs = room.ctx.llm.calls[-1]
        case.check(
            "micro_call_passes_system_user_messages_and_task_kwargs",
            messages[0] == {"role": "system", "content": "be terse"}
            and messages[1] == {"role": "user", "content": "  normalize this  "}
            and kwargs.get("task") == "hermes_swarm_canonicalizer"
            and kwargs.get("max_tokens") == 42
            and float(kwargs.get("timeout") or 0.0) == 5.0,
            as_json({"messages": messages, "kwargs": kwargs})[:400],
        )
        case.check(
            "micro_call_aliases_route_to_registered_tasks",
            acp.classify_utterance(room.ctx, "build a page").get("task") == "hermes_swarm_utterance_classifier"
            and acp.steward_check(room.ctx, "check hygiene").get("task") == "hermes_swarm_steward"
            and acp.resolve_task_key("unknown") == "",
            as_json(
                {
                    "classify": acp.classify_utterance(room.ctx, "build a page").get("task"),
                    "steward": acp.steward_check(room.ctx, "check hygiene").get("task"),
                }
            )[:300],
        )
        missing_llm = acp.complete_micro(SimpleNamespace(), "hello", task="canonicalizer")
        unknown_task = acp.complete_micro(room.ctx, "hello", task="not_a_task")
        denied_ctx = SimpleNamespace(llm=_FakeLlm(fail_with=PermissionError("routing denied")))
        trust_denied = acp.complete_micro(denied_ctx, "hello", task="steward")
        case.check(
            "micro_call_degrades_typed_on_missing_llm_unknown_task_and_trust_denial",
            missing_llm.get("ok") is False
            and missing_llm.get("error_code") == "llm_unavailable"
            and unknown_task.get("ok") is False
            and unknown_task.get("error_code") == "unknown_task"
            and trust_denied.get("ok") is False
            and trust_denied.get("error_code") == "trust_denied"
            and trust_denied.get("task") == "hermes_swarm_steward",
            as_json(
                {
                    "missing_llm": missing_llm.get("error_code"),
                    "unknown_task": unknown_task.get("error_code"),
                    "trust_denied": trust_denied.get("error_code"),
                }
            )[:300],
        )

        # The registration side effects never register a competing DelegationProvider.
        services = commands._ensure_v28_services(room.ctx)
        case.check(
            "zero_competing_delegation_provider_registered",
            providers == [] and isinstance(services, dict),
            as_json({"providers": [type(p).__name__ for p in providers], "services": sorted(services)})[:300],
        )
    finally:
        for name, value in saved_attrs.items():
            if value is sentinel:
                if hasattr(room.ctx, name):
                    delattr(room.ctx, name)
            else:
                setattr(room.ctx, name, value)
        acp.reset_for_tests()

    # ── hive_spawn route / profile_route binding writes the packet and overrides ──
    original_load_config = dc.load_host_config
    dc.load_host_config = lambda: ROUTE_CONFIG  # type: ignore[assignment]
    try:
        planned_coder = next((s for s in room.step_rows() if s.get("name") == "coder-2"), {})
        step_id = int(planned_coder.get("step_id") or 0)
        seen: dict = {}

        def _capture_spawn_step(ctx_, conn_, scope_id_, step_id_, **overrides):
            seen["overrides"] = dict(overrides)
            row = conn_.execute(
                "SELECT work_packet_json FROM steps WHERE scope_id=? AND step_id=?",
                (scope_id_, int(step_id_)),
            ).fetchone()
            seen["packet"] = json.loads(str((row[0] if row else "{}") or "{}"))
            return {"ok": True, "spawned": True}

        wrapped_step = dc.wrap_spawn_step(_capture_spawn_step)

        def _capture_hive_spawn(args=None, session_id="", task_id="", **kwargs):
            return wrapped_step(kwargs.get("ctx"), room.conn, room.scope_id, step_id)

        wrapped_spawn = dc.wrap_hive_spawn(_capture_hive_spawn)
        res_route = wrapped_spawn(
            {"name": "coder-2", "role": "coder", "brief": "build via route", "route": "fast"},
            session_id=room.owner,
            ctx=room.ctx,
        )
        route_packet = dict(seen.get("packet") or {})
        route_overrides = dict(seen.get("overrides") or {})
        case.check(
            "hive_spawn_route_binding_applies_route_overrides",
            bool(res_route.get("ok"))
            and route_overrides.get("model") == "fast-model"
            and route_overrides.get("provider") == "provider-fast"
            and route_overrides.get("service_tier") == "fast"
            and route_overrides.get("reasoning_effort") == "low",
            as_json(route_overrides)[:300],
        )
        case.check(
            "hive_spawn_route_binding_writes_packet_without_secrets",
            route_packet.get("route") == "fast"
            and route_packet.get("route_kind") == "route"
            and route_packet.get("route_model") == "fast-model"
            and SECRET_VALUE not in json.dumps(route_packet, default=str),
            as_json({k: route_packet.get(k) for k in ("route", "route_kind", "route_model", "route_provider")})[:300],
        )

        seen.clear()
        res_profile = wrapped_spawn(
            {"name": "coder-2", "role": "coder", "brief": "build via profile route", "profile_route": "work"},
            session_id=room.owner,
            ctx=room.ctx,
        )
        profile_packet = dict(seen.get("packet") or {})
        profile_overrides = dict(seen.get("overrides") or {})
        case.check(
            "hive_spawn_profile_route_binding_resolves_profile_model_and_provider",
            bool(res_profile.get("ok"))
            and profile_packet.get("profile_route") == "work"
            and profile_packet.get("route_kind") == "profile_route"
            and profile_overrides.get("model") == "work-model"
            and profile_overrides.get("provider") == "work-provider",
            as_json({"packet": {k: profile_packet.get(k) for k in ("profile_route", "route_kind", "route_model")}, "overrides": profile_overrides})[:400],
        )
        case.check(
            "spawn_bridge_is_idempotent",
            dc.wrap_hive_spawn(wrapped_spawn) is wrapped_spawn and dc.wrap_spawn_step(wrapped_step) is wrapped_step,
            "wrapper identity preserved",
        )
        cli_routes = commands._delegation_routes_text(room.ctx)
        case.check(
            "swarm_routes_text_lists_routes_and_points_to_host_config",
            all(tok in cli_routes for tok in ("fast", "deep", "local", "work", "hermes delegation config"))
            and SECRET_VALUE not in cli_routes,
            cli_routes[:300],
        )
    finally:
        dc.load_host_config = original_load_config  # type: ignore[assignment]
        dc.reset_for_tests()

    # ── lanes work; coder-1's real worktree holds the ACP seat ────────────────
    coder_session = room.lane("coder-1", role="coder")
    worktree = room.lane_worktree("coder-1")
    case.check(
        "coder_lane_has_an_isolated_worktree",
        bool(coder_session) and worktree is not None and worktree.is_dir() and worktree.resolve() != room.project.resolve(),
        str(worktree),
    )

    factory_calls: list[dict] = []

    def _factory(**kwargs):
        factory_calls.append(kwargs)
        return _FakeACPClient(**kwargs)

    _FakeACPClient.last = None
    seat = acp.run_acp_seat(
        room.ctx,
        scope_id=room.scope_id,
        child_session=coder_session,
        member={"worktree_path": str(worktree), "role_profile": "coder", "goal": "implement"},
        packet={"acceptance_cmd": _acceptance_cmd("ok")},
        prompt="do the task",
        depth=7,
        client_factory=_factory,
        config={"command": "fake-acp", "args": ["--acp"]},
        timeout=20,
    )
    client = _FakeACPClient.last
    case.check(
        "acp_seat_runs_confined_to_lane_worktree",
        bool(seat.get("ok"))
        and seat.get("driver") == "acp"
        and Path(str(seat.get("cwd") or "")) == worktree.resolve()
        and bool(factory_calls)
        and Path(str(factory_calls[0].get("cwd") or "")) == worktree.resolve(),
        as_json({k: seat.get(k) for k in ("ok", "driver", "cwd", "error_code")})[:300],
    )
    case.check(
        "acp_seat_clamps_depth_to_one",
        seat.get("depth") == 1
        and seat.get("depth_clamped") is True
        and seat.get("verification", {}).get("ok") is True
        and seat.get("verification", {}).get("kind") == "command",
        as_json({"depth": seat.get("depth"), "depth_clamped": seat.get("depth_clamped"), "verification": (seat.get("verification") or {}).get("kind")})[:300],
    )
    case.check(
        "acp_turn_writes_only_inside_the_worktree_and_closes_the_client",
        client is not None
        and client.closed is True
        and bool(client.calls)
        and client.calls[0]["messages"][-1]["content"] == "do the task"
        and (worktree / "acp_marker.txt").is_file()
        and not (room.project / "acp_marker.txt").exists(),
        as_json({"closed": bool(client and client.closed), "worktree_marker": (worktree / "acp_marker.txt").is_file(), "project_marker": (room.project / "acp_marker.txt").exists()})[:300],
    )

    _FakeACPClient.last = None
    refused = acp.run_acp_seat(
        room.ctx,
        scope_id=room.scope_id,
        child_session="worker-no-worktree",
        member={"worktree_path": "", "goal": "no worktree"},
        packet={"project_root": str(room.project)},
        prompt="do it",
        client_factory=_factory,
    )
    case.check(
        "acp_seat_refuses_missing_worktree_without_project_root_fallback",
        refused.get("ok") is False
        and refused.get("error_code") == "acp_cwd_required"
        and _FakeACPClient.last is None,
        as_json({k: refused.get(k) for k in ("ok", "error_code", "cwd")})[:300],
    )
    failed = acp.run_acp_seat(
        room.ctx,
        scope_id=room.scope_id,
        child_session="worker-bad-turn",
        member={"worktree_path": str(worktree), "goal": "wrong marker"},
        packet={"acceptance_cmd": _acceptance_cmd("never")},
        prompt="do it",
        client_factory=_factory,
        config={"command": "fake-acp"},
    )
    case.check(
        "acp_seat_post_turn_verifier_failure_is_typed",
        failed.get("ok") is False
        and failed.get("error_code") == "verifier_failed"
        and (failed.get("verification") or {}).get("ok") is False,
        as_json({k: failed.get(k) for k in ("ok", "error_code")})[:300],
    )

    # Optional host seams: delegation/acp_client/plugin_llm stay outside the five-interface contract.
    adapter = host_adapter.host_adapter()
    case.check(
        "host_adapter_exposes_optional_seams_without_changing_the_five",
        adapter.delegation is not None
        and adapter.acp_client is not None
        and adapter.plugin_llm is not None
        and sorted(s.name for s in adapter.seams())
        == ["child_runner", "daemon_executor", "event_sink", "session_persistence", "tool_registry"],
        as_json([s.name for s in adapter.seams()])[:300],
    )
    saved_mod = sys.modules.get("agent.acp_client")
    fake_mod = types.ModuleType("agent.acp_client")
    setattr(fake_mod, "ACPClient", _FakeACPClient)
    sys.modules["agent.acp_client"] = fake_mod
    host_adapter.reset_for_tests()
    try:
        seam = host_adapter.host_adapter().acp_client
        case.check(
            "host_acp_client_seam_resolves_agent_acp_client",
            seam.available() is True and seam.client_class() is _FakeACPClient,
            as_json({"available": seam.available(), "class": getattr(seam.client_class(), "__name__", "")})[:200],
        )
    finally:
        if saved_mod is None:
            sys.modules.pop("agent.acp_client", None)
        else:
            sys.modules["agent.acp_client"] = saved_mod
        host_adapter.reset_for_tests()

    # ── builders land their edits; the verifier passes the work ───────────────
    wrote = room.write("coder-1", "app.py", "value = 2\n")
    submit_one = room.submit("coder-1", summary="app.py sets value to 2", files=["app.py"])
    case.check(
        "coder_one_landed_edit",
        bool(wrote.get("ok")) and bool(submit_one.get("ok")),
        as_json({"write": wrote.get("ok"), "submit": submit_one.get("ok"), "error": submit_one.get("error_code")})[:300],
    )
    room.lane("coder-2", role="coder", paths=["README.md"])
    room.write("coder-2", "README.md", "# companion routes\n\nvalue is 2\n")
    submit_two = room.submit("coder-2", summary="documented the value change", files=["README.md"])
    case.check("coder_two_landed_docs", bool(submit_two.get("ok")), as_json(submit_two)[:300])

    room.lane("verifier-1", role="verifier")
    passed = room.act(
        "verifier-1",
        "hive_submit",
        {
            "outcome": "done",
            "verdict": "PASS",
            "target": "coder-1",
            "summary": "app.py sets value 2, routes and ACP seat stayed confined, micro-calls routed through ctx.llm",
            "evidence": ["app.py", "README.md"],
        },
    )
    verdict_rows = room.verdicts()
    summary = room.verification_summary()
    passed_ok = bool(passed.get("ok")) and str(passed.get("verdict") or "").upper() == "PASS"
    case.check(
        "verifier_records_pass",
        passed_ok and bool(summary.get("has_judge_pass") or verdict_rows),
        as_json(
            {
                "ok": passed.get("ok"),
                "verdict": passed.get("verdict"),
                "verdicts": len(verdict_rows),
                "has_judge_pass": summary.get("has_judge_pass"),
            }
        )[:300],
    )

    case.extras["s19"] = {
        "routes": [str(o.get("name") or "") for o in options],
        "profiles": [str(p.get("name") or "") for p in profiles],
        "auxiliary_tasks": [k for k, _kw in aux],
        "delegation_providers_registered": len(providers),
        "acp_cwd_confined": bool(seat.get("ok")) and Path(str(seat.get("cwd") or "")) == worktree.resolve(),
    }


SCENARIO = Scenario(number=NUMBER, title=TITLE, row=ROW, kind=KIND, run=run, profile=PROFILE)
