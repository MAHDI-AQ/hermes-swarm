"""v25 ARCH regression tests: dual-mode imports, one config owner, host detection.

ARCH-01  every top-level plugin facade imports in package *and* flat sys.path mode
         from a fresh interpreter (commands.py used to be the lone ImportError).
ARCH-06  ``ui_prefs`` choices/defaults come from ``_policies/config.py`` only,
         the cockpit fallback matches the manifest, and one parser reads the
         plugin version for every consumer.
ARCH-07  ``register()`` detects optional host kwargs (``argument_mode``,
         ``position``/``max_chars``, ``defer``) instead of aborting plugin load
         on an older Hermes signature.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from _kit import PLUGIN_DIR, REPO_ROOT, canonical_version, load

BOARD = load("board_state")
POLICIES = load("policies")
RUNTIME_STATE = load("runtime_state")
BUS = load("bus")
INIT = load("__init__")

DESKTOP_SRC = REPO_ROOT / "desktop-src" / "src"
DESKTOP_BUNDLE = REPO_ROOT / "desktop" / "plugin.js"

TOP_LEVEL_MODULES = tuple(
    sorted(
        path.stem
        for path in PLUGIN_DIR.glob("*.py")
        if path.name != "conftest.py"  # test harness, not a shipped module
    )
)


def _plugin_manifest() -> dict:
    return yaml.safe_load((PLUGIN_DIR / "plugin.yaml").read_text(encoding="utf-8"))


# --------------------------------------------------------------------------- #
# ARCH-01 — package and flat import contracts
# --------------------------------------------------------------------------- #


def _fresh_import(module: str, cwd: Path, package_mode: bool) -> subprocess.CompletedProcess[str]:
    if package_mode:
        # Unified Marketplace root layout: load repo root as a package just like Hermes does.
        pkg_name = "hermes_swarm_pkg"
        target_py = PLUGIN_DIR / ("__init__.py" if module == "__init__" else f"{module}.py")
        full_name = pkg_name if module == "__init__" else f"{pkg_name}.{module}"
        code = (
            "import importlib.util, sys, types; "
            f"pkg = types.ModuleType({pkg_name!r}); "
            f"pkg.__path__ = [{str(PLUGIN_DIR)!r}]; "
            f"pkg.__package__ = {pkg_name!r}; "
            f"sys.modules[{pkg_name!r}] = pkg; "
            f"spec = importlib.util.spec_from_file_location({full_name!r}, {str(target_py)!r}, "
            f"{'submodule_search_locations=[' + repr(str(PLUGIN_DIR)) + ']' if module == '__init__' else ''}); "
            "m = importlib.util.module_from_spec(spec); "
            f"sys.modules[{full_name!r}] = m; "
            "spec.loader.exec_module(m); "
            "print(m.__name__)"
        )
    elif module == "__init__":
        code = "import __init__ as m; print(m.__name__)"
    else:
        code = f"import {module} as m; print(m.__name__)"
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        env=env,
        timeout=90,
    )


@pytest.mark.parametrize("module", TOP_LEVEL_MODULES)
def test_arch01_top_level_module_imports_in_package_mode(module: str) -> None:
    proc = _fresh_import(module, REPO_ROOT, package_mode=True)
    assert proc.returncode == 0, f"package-mode import of {module} failed:\n{proc.stderr}"


@pytest.mark.parametrize("module", TOP_LEVEL_MODULES)
def test_arch01_top_level_module_imports_flat_on_sys_path(module: str) -> None:
    """The loader shape scripts/install.py --verify uses: plugin dir on sys.path."""
    proc = _fresh_import(module, PLUGIN_DIR, package_mode=False)
    assert proc.returncode == 0, f"flat import of {module} failed:\n{proc.stderr}"


def test_arch01_commands_flat_import_exposes_handlers() -> None:
    code = (
        "import commands; "
        "assert commands.__package__ == ''; "
        "assert callable(commands._make_swarm_handler); "
        "assert callable(commands._make_swarm_launch_handler); "
        "print('ok')"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(PLUGIN_DIR),
        capture_output=True,
        text=True,
        env={k: v for k, v in os.environ.items() if k != "PYTHONPATH"},
        timeout=90,
    )
    assert proc.returncode == 0, proc.stderr
    assert "ok" in proc.stdout


# --------------------------------------------------------------------------- #
# ARCH-06 — single owner for ui_prefs enums/defaults + version parser
# --------------------------------------------------------------------------- #


def test_arch06_sanitizer_accepts_every_configured_choice() -> None:
    schema = _plugin_manifest()["config_schema"]
    for key in POLICIES.UI_PREF_ENUM_KEYS:
        choices = tuple(schema[key]["choices"])
        assert tuple(POLICIES.CONFIG_CHOICES[key]) == choices, key
        for choice in choices:
            assert BOARD._sanitize_ui_prefs({key: choice})[key] == choice, (key, choice)

    # The exact regression payload from the audit.
    raw = {
        "mascot_motion": "reduced",
        "default_members_density": "compact",
        "default_topology": "minimal",
        "qa_gate_mode": "adaptive",
        "collapse_completed_threshold": 12,
    }
    out = BOARD._sanitize_ui_prefs(raw)
    assert out["mascot_motion"] == "reduced"
    assert out["default_members_density"] == "compact"
    assert out["default_topology"] == "minimal"
    assert out["qa_gate_mode"] == "adaptive"


def test_arch06_sanitizer_defaults_match_manifest_and_policy() -> None:
    schema = _plugin_manifest()["config_schema"]
    defaults = BOARD._sanitize_ui_prefs({})
    assert set(POLICIES.UI_PREF_KEYS) == {
        "mascot_motion",
        "default_members_density",
        "collapse_completed_threshold",
        "default_topology",
        "qa_gate_mode",
        "notify_on_complete",
    }
    for key in POLICIES.UI_PREF_KEYS:
        assert defaults[key] == schema[key]["default"], key
        assert POLICIES.CONFIG_DEFAULTS[key] == schema[key]["default"], key
    assert defaults == POLICIES.ui_pref_defaults()


def test_arch06_collapse_threshold_zero_and_cap_preserved() -> None:
    assert BOARD._sanitize_ui_prefs({})["collapse_completed_threshold"] == 12
    assert BOARD._sanitize_ui_prefs({"collapse_completed_threshold": 0})[
        "collapse_completed_threshold"
    ] == 0
    assert BOARD._sanitize_ui_prefs({"collapse_completed_threshold": "bad"})[
        "collapse_completed_threshold"
    ] == 12
    assert BOARD._sanitize_ui_prefs({"collapse_completed_threshold": 10_000})[
        "collapse_completed_threshold"
    ] == POLICIES.COLLAPSE_THRESHOLD_CAP


_COLLAPSE_FALLBACK_RE = re.compile(
    r"collapse_completed_threshold\)\s*\|\|\s*(\d+)\)\s*\|\|\s*(\d+)"
)


@pytest.mark.parametrize(
    "source",
    [
        DESKTOP_SRC / "07c-overview-panels.js",
        DESKTOP_SRC / "09c-members-grid.js",
        DESKTOP_BUNDLE,
    ],
    ids=["overview-src", "members-src", "built-bundle"],
)
def test_arch06_cockpit_collapse_fallback_matches_manifest(source: Path) -> None:
    assert source.is_file(), f"missing cockpit artifact {source}"
    text = source.read_text(encoding="utf-8", errors="replace")
    matches = [tuple(int(n) for n in m.groups()) for m in _COLLAPSE_FALLBACK_RE.finditer(text)]
    assert matches, f"no collapse fallback found in {source.name}"
    manifest_default = _plugin_manifest()["config_schema"]["collapse_completed_threshold"]["default"]
    assert all(pair == (manifest_default, manifest_default) for pair in matches), (
        f"{source.name} collapse fallback {matches} != manifest default {manifest_default}"
    )


def test_arch06_version_lockstep_through_one_parser() -> None:
    version = canonical_version()
    manifest = PLUGIN_DIR / "plugin.yaml"
    assert INIT.VERSION == version
    assert BUS.version == version
    assert BUS.VERSION == version
    assert RUNTIME_STATE._read_plugin_yaml_version() == version
    assert BOARD._resolve_plugin_version() == version
    assert POLICIES.read_manifest_version(manifest) == version
    assert POLICIES.parse_manifest_version('version: "9.9.9"  # comment') == "9.9.9"
    assert POLICIES.parse_manifest_version("no version here", "1.2.3") == "1.2.3"
    assert POLICIES.read_manifest_version(PLUGIN_DIR / "missing.yaml", "1.2.3") == "1.2.3"


# --------------------------------------------------------------------------- #
# ARCH-07 — optional host kwargs are detected, never assumed
# --------------------------------------------------------------------------- #


class _Host:
    """Minimal host; subclasses opt into newer kwargs by signature only."""

    def __init__(self) -> None:
        self.tools: list[dict] = []
        self.hooks: list[str] = []
        self.commands: dict[str, dict] = {}
        self.sections: list[tuple[str, dict]] = []
        self.skills: list[tuple[tuple, dict]] = []

    def register_tool(self, name, toolset, schema, handler, **kw):
        self.tools.append({"name": name, "toolset": toolset, "schema": schema, "handler": handler, **kw})

    def register_hook(self, event, fn):
        self.hooks.append(event)

    def register_command(self, name, handler, description="", **kw):
        self.commands[name] = {"handler": handler, "description": description, **kw}

    def register_system_prompt_section(self, section_id, content, **kw):
        self.sections.append((section_id, kw))

    def register_skill(self, *args, **kwargs):
        self.skills.append((args, kwargs))

    def get_config(self, key, default=None):
        return default

    def inject_message(self, session_id, text, **kw):
        return True

    def dispatch_tool(self, name, args=None, *, session_id=""):
        return "{}"


class _OldHostNoDeferNoArgumentMode(_Host):
    def register_tool(self, name, toolset, schema, handler):
        self.tools.append({"name": name, "toolset": toolset, "schema": schema, "handler": handler})

    def register_command(self, name, handler, description=""):
        self.commands[name] = {"handler": handler, "description": description}

    def register_system_prompt_section(self, section_id, content):
        self.sections.append((section_id, {}))

    def register_skill(self, name, path):
        self.skills.append(((name, path), {}))


class _OldPromptSectionNoMaxChars(_Host):
    def register_system_prompt_section(self, section_id, content, position=None):
        self.sections.append((section_id, {"position": position}))


class _ModernHost(_Host):
    def register_tool(self, name, toolset, schema, handler, defer=None, **kw):
        self.tools.append({"name": name, "defer": defer, **kw})

    def register_command(self, name, handler, description="", argument_mode="", **kw):
        self.commands[name] = {"handler": handler, "description": description, "argument_mode": argument_mode}

    def register_system_prompt_section(self, section_id, content, position="", max_chars=0):
        self.sections.append((section_id, {"position": position, "max_chars": max_chars}))

    def register_skill(self, name, path, description=None, frontmatter=None):
        self.skills.append(((name, path), {"description": description, "frontmatter": frontmatter}))


@pytest.fixture()
def registered_env(tmp_path, monkeypatch):
    home = tmp_path / "hermes"
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.yaml").write_text("plugins:\n  enabled:\n    - hermes-swarm\n", encoding="utf-8")
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("LOCALAPPDATA", str(home.parent))
    monkeypatch.delenv("HERMES_SWARM_DB", raising=False)
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)
    RUNTIME_STATE._RUNTIME_CONFIG.update(RUNTIME_STATE._RUNTIME_CONFIG_DEFAULTS)
    yield home
    RUNTIME_STATE._RUNTIME_CONFIG.update(RUNTIME_STATE._RUNTIME_CONFIG_DEFAULTS)


def _assert_full_registration(host: _Host) -> None:
    assert len(host.tools) == 9, [t["name"] for t in host.tools]
    # 18 lifecycle/gate hooks + the session-lifecycle pair (`on_session_delete`,
    # `on_session_finalize`) that must drop a session's conversation-room bindings. The count is
    # the same set `plugin.yaml` declares in `provides_hooks`; `hermes plugins doctor` compares the
    # two, so a new hook fails here until the manifest is updated with it.
    expected_hooks = _plugin_manifest()["provides_hooks"]
    assert set(host.hooks) == set(expected_hooks), (set(host.hooks) ^ set(expected_hooks))
    assert set(host.commands) == {
        "swarm",
        "swarm-status",
        "swarm-goal",
        "swarm-pause",
        "swarm-resume",
        "swarm-replay",
    }
    assert len(host.skills) == 2
    for args, kwargs in host.skills:
        assert len(args) == 2, args  # (name, path) form, no metadata kwargs


def test_arch07_old_host_without_defer_or_argument_mode(registered_env) -> None:
    host = _OldHostNoDeferNoArgumentMode()
    assert INIT.register(host) is None
    _assert_full_registration(host)
    assert host.sections and host.sections[0][0] == "hermes-swarm"
    # defer was unavailable, so the direct-hop prompt section is still registered
    assert [s[0] for s in host.sections] == ["hermes-swarm", "hermes-swarm-host-defer"]
    # no argument_mode: command still registers with the old description kwarg
    assert host.commands["swarm"]["description"]


def test_arch07_prompt_section_without_max_chars(registered_env) -> None:
    host = _OldPromptSectionNoMaxChars()
    host.register_skill = lambda name, path: host.skills.append(((name, path), {}))
    assert INIT.register(host) is None
    _assert_full_registration(host)
    for section_id, kwargs in host.sections:
        assert section_id
        assert "max_chars" not in kwargs
        assert kwargs == {"position": "after_memory"}


def test_arch07_host_without_delegation_provider_or_dispatch_tool(registered_env) -> None:
    class _BareHost(_OldHostNoDeferNoArgumentMode):
        def __getattribute__(self, name):
            # Model an older host that simply has no such API at all.
            if name in ("register_delegation_provider", "dispatch_tool", "on_unload"):
                raise AttributeError(name)
            return super().__getattribute__(name)

    host = _BareHost()
    assert not hasattr(host, "register_delegation_provider")
    assert not hasattr(host, "dispatch_tool")
    assert INIT.register(host) is None
    _assert_full_registration(host)


def test_arch07_modern_host_still_gets_full_metadata(registered_env) -> None:
    host = _ModernHost()
    assert INIT.register(host) is None
    assert len(host.tools) == 9
    # v27 Wave 3.2 cold-chat diet: only hive_scope stays a never-deferred direct tool.
    eager = {tool["name"] for tool in host.tools if tool.get("defer") == "never"}
    assert eager == {"hive_scope"}
    assert host.commands["swarm"]["argument_mode"] == "text"
    assert host.commands["swarm-pause"]["argument_mode"] == "none"
    assert all(kw.get("max_chars") for _, kw in host.sections)
    assert len(host.skills) == 2
    for _args, kwargs in host.skills:
        assert "description" in kwargs and "frontmatter" in kwargs
