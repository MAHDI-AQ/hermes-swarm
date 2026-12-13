"""The conftest module-isolation classifier: keep third-party imports, drop checkout code.

``_drop_new_agent_modules`` forgets modules a test imported from a discovered
hermes-agent checkout so the next test does not inherit their import-time ``HERMES_HOME``.
That checkout also owns its interpreter, so every dependency imported through it
(``fastapi``, ``starlette``, ``pydantic``, pytest plugins…) reports a ``__file__`` under
``<root>/…/site-packages``. Dropping those hands the next test a *second* class set, and
anything built from the first one rejects it (``include_router`` on a stale ``APIRouter``
class, or a silently unrouted prefix: SwarmBench scenario_10 answered 404 for its own
room owner). The classifier must therefore exclude third-party install trees while still
dropping real checkout modules.
"""

from __future__ import annotations

import importlib.util
import os
import sys
import types
from pathlib import Path

import pytest

_CONFTEST = Path(__file__).with_name("conftest.py")


def _load_conftest():
    """The live conftest module when pytest already imported this exact file."""
    live = sys.modules.get("conftest")
    if live is not None and hasattr(live, "_is_agent_path"):
        file = getattr(live, "__file__", None)
        if file and Path(file).resolve() == _CONFTEST.resolve():
            return live
    spec = importlib.util.spec_from_file_location("_swarm_conftest_under_test", _CONFTEST)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


CF = _load_conftest()

ROOT = os.path.join(os.path.abspath(os.sep), "swarm-classifier-hermes-agent")
ROOTS = (CF._norm(ROOT),)  # normalized like ``_hermes_agent_roots()`` returns them


def _join(*parts: str) -> str:
    return os.path.join(ROOT, *parts)


def _mod(file: str) -> types.SimpleNamespace:
    return types.SimpleNamespace(__file__=file, __name__="probe")


@pytest.mark.parametrize(
    "relpath",
    [
        ("agent", "title_generator.py"),
        ("agent", "tool_snapshot.py"),
        ("hermes_cli", "plugins.py"),
        ("tools", "user_device", "__init__.py"),
        ("persistence_assembly.py",),
    ],
)
def test_checkout_modules_are_still_agent_modules(relpath):
    """Real checkout code captures ``HERMES_HOME`` at import: it must be forgotten."""
    path = _join(*relpath)
    assert CF._is_agent_path(path, ROOTS) is True
    assert CF._is_agent_module(_mod(path), ROOTS) is True


def test_checkout_root_itself_counts_as_agent():
    assert CF._is_agent_path(ROOT, ROOTS) is True


@pytest.mark.parametrize(
    "relpath",
    [
        ("venv", "Lib", "site-packages", "fastapi", "__init__.py"),
        ("venv", "lib", "python3.11", "site-packages", "starlette", "routing.py"),
        ("venv", "lib", "python3.12", "dist-packages", "pydantic", "main.py"),
        (".venv", "Lib", "Site-Packages", "anyio", "_core", "_backend.py"),
        ("ci", "stage", "site-packages", "httpx", "_client.py"),
    ],
)
def test_third_party_modules_under_the_checkout_are_never_agent_modules(relpath):
    """A dropped-and-reimported dependency is a second class set: never drop it."""
    path = _join(*relpath)
    assert CF._is_third_party_normalized(CF._norm(path)) is True
    assert CF._is_agent_path(path, ROOTS) is False
    assert CF._is_agent_module(_mod(path), ROOTS) is False


def test_modules_outside_every_root_are_not_agent_modules():
    outside = os.path.join(os.path.abspath(os.sep), "elsewhere", "hermes-agentish", "agent", "x.py")
    assert CF._is_agent_path(outside, ROOTS) is False
    assert CF._is_agent_module(types.SimpleNamespace(), ROOTS) is False  # no __file__


def test_drop_keeps_third_party_and_forgets_checkout_modules():
    """The sweep itself honours the classifier, not just the predicate."""
    kept_name = "_swarm_classifier_probe_third_party"
    dropped_name = "_swarm_classifier_probe_checkout"
    kept = _mod(_join("venv", "Lib", "site-packages", "fastapi", "__init__.py"))
    dropped = _mod(_join("agent", "title_generator.py"))
    sentinel = sys.modules.get(kept_name)
    sys.modules[kept_name] = kept
    sys.modules[dropped_name] = dropped
    try:
        before = frozenset(set(sys.modules) - {kept_name, dropped_name})
        CF._drop_new_agent_modules(before, ROOTS)
        kept_after = sys.modules.get(kept_name)
        dropped_after = dropped_name in sys.modules
    finally:
        if sentinel is not None:
            sys.modules[kept_name] = sentinel
        else:
            sys.modules.pop(kept_name, None)
        sys.modules.pop(dropped_name, None)
    assert kept_after is kept
    assert dropped_after is False


def test_real_dependency_of_the_discovered_checkout_survives_the_sweep():
    """Regression for scenario_10: the host's own ``fastapi``/``starlette`` stay bound."""
    roots = CF._hermes_agent_roots()
    if not roots:
        pytest.skip("no hermes-agent checkout discovered on this host")
    fastapi = pytest.importorskip("fastapi")
    starlette = pytest.importorskip("starlette")
    before = frozenset(set(sys.modules) - {"fastapi", "starlette"})
    CF._drop_new_agent_modules(before, roots)
    assert sys.modules.get("fastapi") is fastapi
    assert sys.modules.get("starlette") is starlette


def test_real_checkout_module_is_still_dropped():
    """The inverse invariant: the host checkout's own modules are forgotten."""
    roots = CF._hermes_agent_roots()
    if not roots:
        pytest.skip("no hermes-agent checkout discovered on this host")
    root = roots[0]
    name = "_swarm_classifier_probe_host_checkout"
    sentinel = sys.modules.get(name)
    sys.modules[name] = _mod(os.path.join(root, "agent", "title_generator.py"))
    try:
        before = frozenset(set(sys.modules) - {name})
        CF._drop_new_agent_modules(before, roots)
    finally:
        sys.modules.pop(name, None)
        if sentinel is not None:
            sys.modules[name] = sentinel
    assert name not in sys.modules
