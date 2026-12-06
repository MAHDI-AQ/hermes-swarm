"""Schema count, token budget, tool handler contract, namespace disjointness, and install dry-run tests."""

from __future__ import annotations

import inspect
import json
import subprocess
import sys
from pathlib import Path

from _kit import load

schemas = load("schemas")
tools = load("tools")

REPO_ROOT = Path(__file__).resolve().parent.parent.parent.parent


def test_toolset_layout_and_token_budgets():
    assert len(schemas.ALL_SCHEMAS) == 8
    names = [s["name"] for s in schemas.ALL_SCHEMAS]
    assert set(names) == {
        "hive_submit",
        "hive_escalate",
        "hive_inbox",
        "hive_post",
        "hive_claim",
        "hive_scope",
        "hive_spawn",
        "hive_wake",
    }

    assert schemas.TOOLSET_LEAF == "swarm-leaf"
    assert schemas.TOOLSET_COLLAB == "swarm-collab"
    assert schemas.TOOLSET_MANAGE == "swarm-manage"

    leaf_names = {s["name"] for s in schemas.TOOLSET_SCHEMAS[schemas.TOOLSET_LEAF]}
    collab_names = {s["name"] for s in schemas.TOOLSET_SCHEMAS[schemas.TOOLSET_COLLAB]}
    manage_names = {s["name"] for s in schemas.TOOLSET_SCHEMAS[schemas.TOOLSET_MANAGE]}

    assert leaf_names == {"hive_submit", "hive_escalate", "hive_inbox"}
    assert collab_names == {"hive_post", "hive_claim"}
    assert manage_names == {"hive_scope", "hive_spawn", "hive_wake"}
    assert leaf_names | collab_names | manage_names == set(names)

    # Approximate token budgets (len(json) / 4): leaf <= 650 tok, all 8 <= 1,700 tok
    leaf_tokens = len(json.dumps(schemas.LEAF_SCHEMAS)) / 4.0
    all_tokens = len(json.dumps(schemas.ALL_SCHEMAS)) / 4.0
    assert leaf_tokens <= 650, f"swarm-leaf too big: {leaf_tokens:.1f} tok"
    assert all_tokens <= 1700, f"all 8 schemas too big: {all_tokens:.1f} tok"


def test_every_schema_has_matching_handler_and_valid_parameters():
    assert set(tools.TOOL_HANDLERS.keys()) == {s["name"] for s in schemas.ALL_SCHEMAS}
    for schema in schemas.ALL_SCHEMAS:
        fn = tools.TOOL_HANDLERS[schema["name"]]
        sig = inspect.signature(fn)
        assert "args" in sig.parameters
        assert "session_id" in sig.parameters
        params = schema["parameters"]
        assert params["type"] == "object"
        assert isinstance(params["properties"], dict)
        for req in params.get("required", []):
            assert req in params["properties"], f"{schema['name']} missing required property {req}"


def test_hive_scope_schema_exposes_parent_step_id():
    props = schemas.HIVE_SCOPE["parameters"]["properties"]
    assert "parent_step_id" in props, "HIVE_SCOPE schema must expose parent_step_id used by tools.hive_scope"


def test_tool_namespaces_disjoint():
    proc = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "check_tool_namespaces.py"),
            "--ours",
            str(REPO_ROOT / "packages" / "plugin" / "plugin.yaml"),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Namespace check failed:\n{proc.stdout}\n{proc.stderr}"


def test_install_dry_run_succeeds():
    proc = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "install.py"), "--dry-run"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"install.py --dry-run failed:\n{proc.stdout}\n{proc.stderr}"
    assert "board" not in proc.stdout.lower().replace("board_state", ""), "legacy board/ copy should be removed"
    assert "store_schema.py" not in proc.stderr
