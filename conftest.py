"""Pytest configuration for the hermes-swarm plugin test suite.

Registers the plugin root directory under the importable package name
``hermes_swarm`` and ensures pytest collects the plugin root as a plain
directory rather than a Python test package when running ``pytest tests``.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parent


def _register_plugin_package() -> None:
    if "hermes_swarm" in sys.modules:
        return
    init_file = _REPO_ROOT / "__init__.py"
    if not init_file.is_file():
        return
    spec = importlib.util.spec_from_file_location(
        "hermes_swarm",
        str(init_file),
        submodule_search_locations=[str(_REPO_ROOT)],
    )
    if spec is None or spec.loader is None:
        return
    module = importlib.util.module_from_spec(spec)
    module.__path__ = [str(_REPO_ROOT)]
    sys.modules["hermes_swarm"] = module
    spec.loader.exec_module(module)


_register_plugin_package()


class _RootDirCollectorPlugin:
    @pytest.hookimpl(tryfirst=True)
    def pytest_collect_directory(
        self, path: Path, parent: pytest.Collector
    ) -> pytest.Collector | None:
        if path.resolve() == _REPO_ROOT:
            return pytest.Dir.from_parent(parent, path=path)
        return None


def pytest_configure(config: pytest.Config) -> None:
    if not config.pluginmanager.has_plugin("hermes_swarm_root_dir"):
        config.pluginmanager.register(_RootDirCollectorPlugin(), name="hermes_swarm_root_dir")
