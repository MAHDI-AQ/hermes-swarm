"""Permanent Slop Radar #8: 4-Way Config Parity, Facade Safety & Runtime State Isolation Gate."""
from __future__ import annotations

import ast
import re
import subprocess
import sys
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _tracked_non_test_py() -> list[Path]:
    out = subprocess.check_output(
        ["git", "-C", str(REPO_ROOT), "ls-files", "*.py"],
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return [
        REPO_ROOT / line.strip()
        for line in out.splitlines()
        if line.strip() and not line.strip().startswith("tests/") and (REPO_ROOT / line.strip()).is_file()
    ]


def test_four_way_config_and_choices_parity() -> None:
    """plugin.yaml <-> _policies/config.py <-> _hooks/state.py <-> desktop-src/src/13b-settings.js."""
    manifest = yaml.safe_load((REPO_ROOT / "plugin.yaml").read_text(encoding="utf-8"))
    schema = manifest["config_schema"]

    from _policies import config as pcfg
    from _hooks import state as hstate

    # Every schema key with choices in plugin.yaml must match _policies/config.py CONFIG_CHOICES.
    for key, spec in schema.items():
        if isinstance(spec, dict) and isinstance(spec.get("choices"), list):
            yaml_choices = {str(c) for c in spec["choices"]}
            pol_choices = pcfg.CONFIG_CHOICES.get(key)
            if pol_choices is not None:
                assert {str(c) for c in pol_choices} == yaml_choices, (
                    f"Choice mismatch for {key}: plugin.yaml={yaml_choices} vs _policies/config.py={pol_choices}"
                )

    # Critical Sovereign/0=unlimited defaults must stay aligned across manifest, policy, and hook state.
    for key, expected_default in (
        ("budget_freeze_action", "pause_workers"),
        ("proactive_suggestions", "off"),
        ("max_cost_usd_default", 0),
        ("launch_tokens_per_seat", 0),
    ):
        assert schema[key]["default"] == expected_default, f"plugin.yaml {key} default drifted"
        assert pcfg.CONFIG_DEFAULTS.get(key) == expected_default, f"_policies/config.py {key} default drifted"
        if hasattr(hstate, "CONFIG_DEFAULTS"):
            assert hstate.CONFIG_DEFAULTS.get(key) == expected_default, f"_hooks/state.py {key} default drifted"

    # Desktop fallback choices in 13b-settings.js must match plugin.yaml (never stale 'always').
    settings_js = (REPO_ROOT / "desktop-src" / "src" / "13b-settings.js").read_text(encoding="utf-8")
    assert "'always'" not in settings_js and '"always"' not in settings_js, (
        "Stale 'always' choice found in 13b-settings.js (expected 'frequent')"
    )
    for choice in schema["proactive_suggestions"]["choices"]:
        assert f"'{choice}'" in settings_js or f'"{choice}"' in settings_js, (
            f"13b-settings.js missing proactive_suggestions choice {choice!r}"
        )


def test_zero_bare_sys_modules_hijack_writes() -> None:
    """Ban bare sys.modules['bus'|'schemas'|'loop_driver'] = ... writes in non-test Python."""
    pat = re.compile(r'sys\.modules\[\s*["\'](bus|schemas|loop_driver)["\']\s*\]\s*=')
    hits: list[str] = []
    for path in _tracked_non_test_py():
        rel = path.relative_to(REPO_ROOT).as_posix()
        src = path.read_text(encoding="utf-8")
        for m in pat.finditer(src):
            ln = src.count("\n", 0, m.start()) + 1
            hits.append(f"{rel}:{ln}: {m.group(0)}")
    assert not hits, f"Bare sys.modules hijack writes found: {hits}"


def test_facade_delattr_never_deletes_submodule_attributes() -> None:
    """Facade __delattr__ must only remove attributes from self.__dict__, never underlying submodules."""
    for rel in ("_bus/__init__.py", "_policies/facade.py", "board_state.py"):
        src = (REPO_ROOT / rel).read_text(encoding="utf-8")
        tree = ast.parse(src, filename=rel)
        found = False
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == "__delattr__":
                found = True
                body_src = ast.get_source_segment(src, node) or ""
                assert "self.__dict__" in body_src, f"{rel} __delattr__ does not guard self.__dict__"
                assert "delattr(" not in body_src, f"{rel} __delattr__ delegates delattr() to submodule!"
        assert found, f"Expected __delattr__ in {rel}"


def test_no_runtime_state_writes_into_plugin_root() -> None:
    """EL-13: zero runtime __file__-relative mutable writes or state/ directory inside <REPO_ROOT>."""
    assert not (REPO_ROOT / "state").exists(), "EL-13 violation: <REPO_ROOT>/state exists"
    hits: list[str] = []
    for path in _tracked_non_test_py():
        rel = path.relative_to(REPO_ROOT).as_posix()
        if rel.startswith("scripts/"):
            continue
        src = path.read_text(encoding="utf-8")
        for i, ln in enumerate(src.splitlines(), 1):
            s = ln.strip()
            if s.startswith("#") or "docstring" in s:
                continue
            if "__file__" in s and any(
                tok in s for tok in ("write_text", "write_bytes", "mkdir", "sqlite3.connect", "NamedTemporaryFile")
            ):
                hits.append(f"{rel}:{i}: {s[:120]}")
    assert not hits, f"Potential EL-13 plugin-root mutable writes: {hits}"
