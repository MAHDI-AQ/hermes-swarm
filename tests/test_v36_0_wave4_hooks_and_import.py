"""Wave 4 invariants: zero bus.scope_* setattr monkey-patching + shared plugin_import helper."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

import _bus.scopes as scopes_mod
import _hooks.lifecycle as lifecycle_mod
import plugin_import

PLUGIN_ROOT = Path(__file__).resolve().parent.parent


def test_lifecycle_has_zero_bus_scope_setattr_monkey_patches():
    src = (PLUGIN_ROOT / "_hooks" / "lifecycle.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    patched: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "setattr"
            and len(node.args) >= 2
            and isinstance(node.args[1], ast.Constant)
            and isinstance(node.args[1].value, str)
            and node.args[1].value.startswith("scope_")
        ):
            patched.append((node.lineno, node.args[1].value))
    assert patched == [], f"Unexpected bus.scope_* setattr monkey-patches: {patched}"


def test_scope_hook_registry_supports_resume_and_reopen_idempotently():
    calls: list[tuple[str, str]] = []

    def _h_resume(conn, *, scope_id="", **kw):
        calls.append(("resume", scope_id))

    def _h_reopen(conn, *, scope_id="", **kw):
        calls.append(("reopen", scope_id))

    scopes_mod.register_scope_hook("post_resume", _h_resume, name="_test_w4_resume")
    scopes_mod.register_scope_hook("post_resume", _h_resume, name="_test_w4_resume")
    scopes_mod.register_scope_hook("post_reopen", _h_reopen, name="_test_w4_reopen")
    try:
        scopes_mod._fire_scope_hooks("post_resume", None, scope_id="sc-r1", result={"ok": True})
        scopes_mod._fire_scope_hooks("post_reopen", None, scope_id="sc-r2", result={"ok": True})
        assert calls == [("resume", "sc-r1"), ("reopen", "sc-r2")]
    finally:
        scopes_mod.unregister_scope_hook("post_resume", "_test_w4_resume")
        scopes_mod.unregister_scope_hook("post_reopen", "_test_w4_reopen")


def test_plugin_import_helper_flat_and_optional():
    assert plugin_import.root_package("hermes_swarm._bus.scopes") == "hermes_swarm"
    assert plugin_import.root_package("") == ""
    mod = plugin_import.import_plugin_module("path_utils")
    assert mod is not None and hasattr(mod, "clamp_nonneg_int")
    assert plugin_import.import_plugin_module("definitely_missing_xyz_123", optional=True) is None
    with pytest.raises(ImportError):
        plugin_import.import_plugin_module("definitely_missing_xyz_123")
    sib = plugin_import.import_sibling("scopes", "_bus")
    assert sib is not None and hasattr(sib, "register_scope_hook")


def test_brain_and_user_stop_hooks_install_via_registry():
    assert lifecycle_mod._install_brain_scope_lifecycle_hooks() is True
    assert lifecycle_mod._install_user_stop_clear_hooks() is True
