"""Version consistency — one version per package, ``plugin.yaml`` canonical.

Rules this file enforces:

- the plugin ships **one** version: ``plugin.yaml``, ``__init__.VERSION`` and the
  bundled skill's frontmatter must all carry it, because the host reads the
  manifest, the code reports it, and the skill is installed with the plugin;
- ``docs/BOARD-API.md`` documents the payload version the server actually
  serves, so a reader writing a client is not lied to;
- ``packages/desktop`` and ``packages/mcp`` are separate packages with their own
  versions. They are *not* forced to equal the plugin's — they release on their
  own schedule — so this file only asserts they declare a version at all, and
  README says so.

Run from the repo root:
  uv run --no-project --with pytest python -m pytest packages/plugin/tests -q
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from _kit import PLUGIN_DIR, load

REPO_ROOT = PLUGIN_DIR.parent.parent
SEMVER = re.compile(r"^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$")


def _declared_version(path: Path) -> str:
    """The ``version:`` line of a manifest or a frontmatter block.

    ``plugin.yaml`` is plain YAML and the skill is frontmatter; both put the key
    at column 0, so one pattern reads both without a YAML dependency.
    """
    text = path.read_text(encoding="utf-8")
    match = re.search(r"^version:\s*(.+?)\s*$", text, re.MULTILINE)
    if match is None:
        raise AssertionError(f"{path.name} declares no version")
    return match.group(1).strip().strip("\"'")


def plugin_yaml_version() -> str:
    return _declared_version(PLUGIN_DIR / "plugin.yaml")


def skill_version() -> str:
    return _declared_version(PLUGIN_DIR / "skills" / "swarm-cooperation" / "SKILL.md")


def test_one_version_across_manifest_code_and_skill():
    yaml_version = plugin_yaml_version()
    assert SEMVER.match(yaml_version), yaml_version
    assert load("__init__").VERSION == yaml_version, (
        "packages/plugin/__init__.py VERSION drifted from plugin.yaml (canonical)"
    )
    assert skill_version() == yaml_version, (
        "packages/plugin/skills/swarm-cooperation/SKILL.md version drifted from plugin.yaml"
    )


def test_board_api_documents_the_served_payload_version():
    """Every ``"v": N`` in the API doc is the number ``/state`` actually sends."""
    served = load("board_server").API_VERSION
    text = (REPO_ROOT / "docs" / "BOARD-API.md").read_text(encoding="utf-8")
    documented = {int(n) for n in re.findall(r'"v":\s*(\d+)', text)}

    assert documented, "docs/BOARD-API.md no longer shows a `v` field"
    assert documented == {served}, f"BOARD-API.md says {documented}, server serves {served}"


def test_other_packages_declare_their_own_version():
    """Desktop and MCP version themselves; the test only requires a version."""
    desktop = json.loads(
        (REPO_ROOT / "packages" / "desktop" / ".hermes-package.json").read_text(encoding="utf-8")
    )
    assert SEMVER.match(str(desktop["version"])), desktop["version"]

    server = (REPO_ROOT / "packages" / "mcp" / "server.py").read_text(encoding="utf-8")
    match = re.search(r'^SERVER_VERSION\s*=\s*"([^"]+)"', server, re.MULTILINE)
    assert match is not None, "packages/mcp/server.py lost SERVER_VERSION"
    assert SEMVER.match(match.group(1)), match.group(1)


def test_readme_states_the_version_rule():
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert "plugin.yaml" in readme and "is canonical" in readme, (
        "README must say which file owns the version when packages drift"
    )
