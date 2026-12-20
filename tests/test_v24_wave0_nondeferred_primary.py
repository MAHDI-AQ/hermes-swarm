"""Wave 0.4 tests: generic non-deferred plugin tool registration (defer='never' / never_defer)
and Primary hive_* tool wiring in hermes-swarm register(ctx).
"""

from __future__ import annotations

import inspect
import sys
from pathlib import Path

import pytest
from _kit import find_hermes_agent_dir, load

init = load("__init__")
schemas = load("schemas")

EXPECTED_HIVE_TOOLS = {
    "hive_submit",
    "hive_inbox",
    "hive_post",
    "hive_memory",
    "hive_artifact",
    "hive_task",
    "hive_review",
    "hive_scope",
    "hive_spawn",
}


class _ModernPluginCtx:
    """Context whose register_tool advertises the generic defer parameter."""

    def __init__(self):
        self.config: dict = {}
        self.tools: list[dict] = []
        self.hooks: dict[str, object] = {}
        self.commands: dict[str, dict] = {}
        self.skills: dict[str, object] = {}
        self.prompt_sections: dict[str, object] = {}
        self.delegation_providers: list[object] = []

    def register_tool(self, *, name, toolset, schema, handler, defer="auto"):
        self.tools.append(
            {"name": name, "toolset": toolset, "schema": schema, "handler": handler, "defer": defer}
        )

    def register_hook(self, name, fn):
        self.hooks[name] = fn

    def register_command(self, name, fn, **kwargs):
        self.commands[name] = {"fn": fn, **kwargs}

    def register_skill(self, name, path):
        self.skills[name] = path

    def register_system_prompt_section(self, name, fn, **kwargs):
        self.prompt_sections[name] = fn

    def register_delegation_provider(self, provider):
        self.delegation_providers.append(provider)


class _LegacyDummyCtx:
    """Older Hermes / test context whose register_tool does NOT accept defer."""

    def __init__(self):
        self.config: dict = {}
        self.tools: list[dict] = []
        self.hooks: dict[str, object] = {}
        self.commands: dict[str, dict] = {}
        self.skills: dict[str, object] = {}
        self.prompt_sections: dict[str, object] = {}
        self.delegation_providers: list[object] = []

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
        self.delegation_providers.append(provider)


def test_register_passes_defer_never_only_on_the_cold_entry_door(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    ctx = _ModernPluginCtx()
    init.register(ctx)

    by_name = {t["name"]: t for t in ctx.tools}
    assert set(by_name) == EXPECTED_HIVE_TOOLS
    assert len(by_name) == 9
    # v27 Wave 3.2 cold-chat diet: only hive_scope stays direct; the other eight schemas
    # remain deferrable so a cold non-swarm chat never pays for them.
    assert by_name["hive_scope"]["defer"] == "never"
    for name, entry in by_name.items():
        if name == "hive_scope":
            continue
        assert entry["defer"] == "auto", f"{name} must stay deferrable, not eager"


def test_register_falls_back_cleanly_on_legacy_ctx_without_defer(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    ctx = _LegacyDummyCtx()
    init.register(ctx)

    registered_names = {t["name"] for t in ctx.tools}
    assert registered_names == EXPECTED_HIVE_TOOLS
    assert len(ctx.tools) == 9
    for entry in ctx.tools:
        assert "defer" not in entry


def _ensure_hermes_agent_importable():
    raw_root = find_hermes_agent_dir()
    if raw_root is None:
        pytest.skip("Local hermes-agent checkout not present")
    root = Path(raw_root)
    root_str = str(root)
    if root_str not in sys.path:
        sys.path.insert(0, root_str)
    try:
        import tools.deferral as deferral
        from tools.registry import registry
        from hermes_cli.plugins_context import PluginContext
    except ModuleNotFoundError:
        py_ver = f"python{sys.version_info.major}.{sys.version_info.minor}"
        for sp in (
            root / "venv" / "Lib" / "site-packages",
            root / "venv" / "lib" / py_ver / "site-packages",
        ):
            if sp.is_dir() and str(sp) not in sys.path:
                sys.path.append(str(sp))
        try:
            import tools.deferral as deferral
            from tools.registry import registry
            from hermes_cli.plugins_context import PluginContext
        except Exception as exc:
            pytest.skip(f"hermes-agent modules unavailable in this venv: {exc}")
    except Exception as exc:
        pytest.skip(f"hermes-agent modules unavailable in this venv: {exc}")
    return deferral, registry, PluginContext


def test_live_hermes_deferral_never_defer_registry_and_config(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    deferral, registry, PluginContext = _ensure_hermes_agent_importable()

    # Signature check confirms decorators (@_serialized_replacement / abandoned-load guard) keep `defer`.
    sig = inspect.signature(PluginContext.register_tool)
    if "defer" not in sig.parameters:
        pytest.skip("host hermes-agent PluginContext has no defer=; plugin falls back to _supported_kwargs")
    assert "defer" in sig.parameters
    assert sig.parameters["defer"].default == "auto"

    eager_tool = "test_wave04_eager_plugin_tool"
    normal_tool = "test_wave04_normal_plugin_tool"
    cfg_tool = "test_wave04_cfg_never_defer_tool"
    schema_for = lambda n: {"name": n, "description": f"Test tool {n}", "parameters": {"type": "object", "properties": {}}}
    td_for = lambda n: {"type": "function", "function": schema_for(n)}

    for name in (eager_tool, normal_tool, cfg_tool):
        registry.register(
            name=name,
            toolset="test-wave04-plugin",
            schema=schema_for(name),
            handler=lambda args, **kw: "{}",
        )

    try:
        # Before opting in, all three plugin tools are deferrable.
        assert deferral.is_deferrable_tool_name(eager_tool) is True
        assert deferral.is_deferrable_tool_name(normal_tool) is True
        assert deferral.is_deferrable_tool_name(cfg_tool) is True

        # Runtime never-defer registration keeps eager_tool direct, while normal_tool still defers.
        deferral.register_never_defer_tool(eager_tool)
        assert deferral.is_deferrable_tool_name(eager_tool) is False
        assert deferral.is_deferrable_tool_name(normal_tool) is True

        # Assembly with config never_defer also keeps cfg_tool direct while normal_tool activates the bridge.
        cfg = deferral.ToolSearchConfig.from_raw({"enabled": "on", "never_defer": [cfg_tool]})
        assembled = deferral.assemble_tool_defs(
            [td_for(eager_tool), td_for(normal_tool), td_for(cfg_tool)],
            context_length=64_000,
            config=cfg,
        )
        visible_names = {td["function"]["name"] for td in assembled.tool_defs}
        assert assembled.activated is True
        assert eager_tool in visible_names
        assert cfg_tool in visible_names
        assert normal_tool not in visible_names
        assert deferral.BRIDGE_TOOL_NAMES <= visible_names

        # Unregistering restores normal deferral behavior.
        deferral.unregister_never_defer_tool(eager_tool)
        assert deferral.is_deferrable_tool_name(eager_tool) is True
    finally:
        deferral.unregister_never_defer_tool(eager_tool)
        for name in (eager_tool, normal_tool, cfg_tool):
            registry.deregister(name)


def test_live_plugin_context_register_tool_defer_never_and_unload_cleanup(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    deferral, registry, PluginContext = _ensure_hermes_agent_importable()
    from hermes_cli.plugins import PluginManager
    from hermes_cli.plugins_manifest import PluginManifest

    if "defer" not in inspect.signature(PluginContext.register_tool).parameters:
        pytest.skip("host hermes-agent PluginContext has no defer=; plugin falls back to _supported_kwargs")

    eager_tool = "test_wave04_ctx_eager_tool"
    default_tool = "test_wave04_ctx_default_tool"
    schema_for = lambda n: {"name": n, "description": f"Ctx tool {n}", "parameters": {"type": "object", "properties": {}}}

    mgr = PluginManager()
    manifest = PluginManifest(name="wave04-test-plugin", version="1.0.0", path=tmp_path)
    ctx = PluginContext(manifest, mgr)

    h_eager = ctx.register_tool(
        name=eager_tool,
        toolset="wave04-test-ts",
        schema=schema_for(eager_tool),
        handler=lambda args, **kw: "{}",
        defer="never",
    )
    h_default = ctx.register_tool(
        name=default_tool,
        toolset="wave04-test-ts",
        schema=schema_for(default_tool),
        handler=lambda args, **kw: "{}",
    )
    try:
        assert h_eager is not None
        assert h_default is not None
        assert deferral.is_deferrable_tool_name(eager_tool) is False
        assert deferral.is_deferrable_tool_name(default_tool) is True

        # Disposing the registration handle (plugin unload path) removes eager_tool from _NEVER_DEFER_TOOLS.
        h_eager.dispose()
        assert eager_tool not in deferral._NEVER_DEFER_TOOLS
        # Re-registering without defer="never" confirms it now defers normally again.
        h_re = ctx.register_tool(
            name=eager_tool,
            toolset="wave04-test-ts",
            schema=schema_for(eager_tool),
            handler=lambda args, **kw: "{}",
        )
        try:
            assert deferral.is_deferrable_tool_name(eager_tool) is True
        finally:
            if h_re is not None:
                h_re.dispose()
    finally:
        if h_eager is not None:
            h_eager.dispose()
        if h_default is not None:
            h_default.dispose()
        deferral.unregister_never_defer_tool(eager_tool)
        registry.deregister(eager_tool)
        registry.deregister(default_tool)
