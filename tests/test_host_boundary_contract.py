"""Permanent Slop Radar #6: Host Boundary, Packaging & Native Titling Contract Gate."""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def test_plugin_manifest_structure_and_minimal_capabilities() -> None:
    manifest = yaml.safe_load((REPO_ROOT / "plugin.yaml").read_text(encoding="utf-8"))
    assert isinstance(manifest, dict)
    assert manifest["name"] == "hermes-swarm"
    assert re.fullmatch(r"0\.\d+\.\d+", str(manifest["version"])), (
        f"Expected permanent pre-1.0 semver 0.<minor>.<patch>, got {manifest['version']!r}"
    )
    # EL-04: declare only actively used capabilities.
    assert manifest.get("capabilities") == ["conversation.cards"]
    tools = list(manifest.get("provides_tools") or [])
    assert len(tools) == 9 and all(t.startswith("hive_") for t in tools)
    hooks = list(manifest.get("provides_hooks") or [])
    assert len(hooks) >= 20


def test_provides_tools_match_schemas() -> None:
    manifest = yaml.safe_load((REPO_ROOT / "plugin.yaml").read_text(encoding="utf-8"))
    import schemas

    schema_names = {
        str(s.get("name") or "")
        for s in getattr(schemas, "ALL_SCHEMAS", [])
        if isinstance(s, dict)
    }
    assert set(manifest["provides_tools"]) == schema_names


def _extract_registered_hooks_ast(path: Path) -> set[str]:
    """Extract hook names passed to ``*.register_hook(...)`` or tuple-loop tables via AST."""
    import ast

    src = path.read_text(encoding="utf-8")
    tree = ast.parse(src, filename=str(path))
    found: set[str] = set()
    for node in ast.walk(tree):
        # Direct calls: ctx.register_hook("name", fn) or reg("name", fn)
        if isinstance(node, ast.Call):
            fn = node.func
            is_reg = (
                (isinstance(fn, ast.Attribute) and fn.attr == "register_hook")
                or (isinstance(fn, ast.Name) and fn.id in ("reg", "register_hook"))
            )
            if is_reg and node.args:
                arg0 = node.args[0]
                if isinstance(arg0, ast.Constant) and isinstance(arg0.value, str):
                    found.add(arg0.value)
        # Tuple loops: for hook_name, fn in (("subagent_start", ...), ...)
        if isinstance(node, ast.For):
            tgt = node.target
            if isinstance(tgt, ast.Tuple) and tgt.elts:
                first_id = getattr(tgt.elts[0], "id", "")
                if first_id == "hook_name" and isinstance(node.iter, (ast.Tuple, ast.List)):
                    for elt in node.iter.elts:
                        if isinstance(elt, (ast.Tuple, ast.List)) and elt.elts:
                            e0 = elt.elts[0]
                            if isinstance(e0, ast.Constant) and isinstance(e0.value, str):
                                found.add(e0.value)
    return found


def test_provides_hooks_registered_in_plugin_entrypoint() -> None:
    """R3: AST-verify every declared provides_hooks entry is genuinely passed to register_hook()."""
    manifest = yaml.safe_load((REPO_ROOT / "plugin.yaml").read_text(encoding="utf-8"))
    declared = set(manifest["provides_hooks"])
    init_path = REPO_ROOT / "__init__.py"
    cards_path = REPO_ROOT / "_host" / "messaging_cards.py"
    registered = _extract_registered_hooks_ast(init_path)
    init_src = init_path.read_text(encoding="utf-8")
    # Include messaging_cards hooks only when __init__.py actually wires its registration helper.
    if "register_gateway_event_hook" in init_src or "register_messaging_surfaces" in init_src:
        registered |= _extract_registered_hooks_ast(cards_path)
    missing = sorted(declared - registered)
    assert not missing, f"Declared provides_hooks not AST-registered in entrypoint/messaging_cards: {missing}"


def test_unified_package_layout_clean() -> None:
    import tomllib

    pyproject_doc = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert "build-system" not in pyproject_doc
    assert pyproject_doc.get("project", {}).get("dependencies") == []
    assert not (REPO_ROOT / "package.json").exists()
    assert not (REPO_ROOT / ".hermes-package.json").exists()
    assert not (REPO_ROOT / "src").exists()
    desktop_entries = sorted(p.name for p in (REPO_ROOT / "desktop").iterdir())
    assert desktop_entries == ["plugin.js"], f"desktop/ must contain only plugin.js, got {desktop_entries}"


def test_zero_antigravity_hermes_bridge_imports() -> None:
    out = subprocess.check_output(
        ["git", "-C", str(REPO_ROOT), "ls-files"],
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    hits: list[str] = []
    for rel in out.splitlines():
        rel = rel.strip()
        if not rel or rel.startswith(("tests/", "docs/")) or rel == "scripts/check_tool_namespaces.py":
            continue
        if not rel.endswith((".py", ".js", ".mjs")):
            continue
        src = (REPO_ROOT / rel).read_text(encoding="utf-8", errors="replace")
        for i, ln in enumerate(src.splitlines(), 1):
            low = ln.lower()
            if "antigravity" in low and ("import " in low or "from " in low or "require(" in low):
                hits.append(f"{rel}:{i}: {ln.strip()}")
    assert not hits, f"Forbidden antigravity-hermes-bridge imports: {hits}"


def test_native_hermes_titling_contract_and_stratum0_intact() -> None:
    from _hooks import opt_in

    for sym in (
        "_extract_swarm_goal_for_title",
        "_maybe_title_swarm_session",
        "_format_clean_subagent_title",
        "_maybe_title_subagent_session",
        "_maybe_title_composer_paste_session",
    ):
        assert callable(getattr(opt_in, sym, None)), f"missing native titling helper {sym}"

    # Verify /swarm dispatch goal extractor strips [System note: ...] cleanly while ignoring wakeups.
    armed = (
        "[System note: /swarm armed — Primary cognitive dispatch]\n"
        "Goal:\nBuild a tiny orbital arcade game\n\n"
        "<workspace_facts>\nroot=/example\n</workspace_facts>\n"
    )
    assert opt_in._extract_swarm_goal_for_title(armed) == "Build a tiny orbital arcade game"
    assert opt_in._extract_swarm_goal_for_title("[System note: swarm wakeup] ping") == ""
    assert opt_in._extract_swarm_goal_for_title("ordinary chat message") == ""

    # EL-08: Stratum-0 prefix must remain at byte 0 of compiled child packets.
    wp_src = (REPO_ROOT / "_runner" / "work_packet.py").read_text(encoding="utf-8")
    assert "stratum0_block" in wp_src
    assert opt_in._format_clean_subagent_title(
        role_name="@sim",
        objective="Pure physics loop",
        goal="CONTEXT: [Stratum 0 — fixed]\n[sw-abc#2] Pure physics loop",
    ).startswith("Subagent: @sim")


def test_python_311_syntax_compatibility_across_repo() -> None:
    """pyproject.toml declares requires-python >=3.11 (Hermes Desktop venv runs 3.11);
    never allow Python 3.12+ syntax (e.g. backslashes in f-string expressions) to break live import.
    """
    import ast

    errors: list[str] = []
    for path in sorted(REPO_ROOT.rglob("*.py")):
        if any(
            part in (".git", "__pycache__", "node_modules", ".pytest_cache")
            or part.startswith(".venv")
            or part.startswith("venv")
            for part in path.parts
        ):
            continue
        src = path.read_text(encoding="utf-8", errors="replace")
        try:
            ast.parse(src, filename=str(path), feature_version=(3, 11))
        except SyntaxError as exc:
            rel = path.relative_to(REPO_ROOT).as_posix()
            errors.append(f"{rel}:{exc.lineno}: {exc.msg}")
    assert not errors, f"Python 3.11 syntax errors found: {errors}"
