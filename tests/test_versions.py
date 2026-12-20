"""Version consistency — single source of truth, ``plugin.yaml`` canonical.

Rules this file enforces:

- the unified Marketplace package ships **one** version: ``plugin.yaml``,
  ``pyproject.toml``, ``__init__.VERSION``, bundled ``skills/*/SKILL.md``
  frontmatter, and ``desktop/plugin.js`` (``PLUGIN_VERSION_FALLBACK``) must all
  carry it;
- runtime Python files never hardcode semver literals (``scripts/bump_version.py --check``);
- ``docs/BOARD-API.md`` documents the payload version the server actually
  serves, so a reader writing a client is not lied to.

Run from the repo root:
  pytest tests/test_versions.py -q
"""

from __future__ import annotations

import re
import subprocess
import sys
import tomllib
from pathlib import Path

from _kit import PLUGIN_DIR, load

REPO_ROOT = PLUGIN_DIR
SEMVER = re.compile(r"^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$")


def _declared_version(path: Path) -> str:
    """The ``version:`` line of a manifest or a frontmatter block."""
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
        "__init__.py VERSION drifted from plugin.yaml (canonical)"
    )
    assert skill_version() == yaml_version, (
        "skills/swarm-cooperation/SKILL.md version drifted from plugin.yaml"
    )
    assert _declared_version(PLUGIN_DIR / "skills" / "swarm" / "SKILL.md") == yaml_version, (
        "skills/swarm/SKILL.md version drifted from plugin.yaml"
    )
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject["project"]["version"] == yaml_version, (
        "pyproject.toml version drifted from plugin.yaml"
    )
    desktop_js = (REPO_ROOT / "desktop" / "plugin.js").read_text(encoding="utf-8")
    assert f"PLUGIN_VERSION_FALLBACK = '{yaml_version}'" in desktop_js, (
        "desktop/plugin.js PLUGIN_VERSION_FALLBACK drifted from plugin.yaml"
    )


def test_bump_version_check_gate_passes():
    script = REPO_ROOT / "scripts" / "bump_version.py"
    res = subprocess.run([sys.executable, str(script), "--check"], capture_output=True, text=True, check=False)
    assert res.returncode == 0, (res.stdout or "") + (res.stderr or "")


def test_board_api_documents_the_served_payload_version():
    """Every ``"v": N`` in the API doc is the number ``/state`` actually sends."""
    served = load("board_state").API_VERSION
    text = (REPO_ROOT / "docs" / "BOARD-API.md").read_text(encoding="utf-8")
    documented = {int(n) for n in re.findall(r'"v":\s*(\d+)', text)}

    assert documented, "docs/BOARD-API.md no longer shows a `v` field"
    assert documented == {served}, f"BOARD-API.md says {documented}, server serves {served}"


def test_no_committed_hermes_package_marker_or_root_package_json():
    assert not (REPO_ROOT / ".hermes-package.json").exists()
    assert not (REPO_ROOT / "desktop" / ".hermes-package.json").exists()
    assert not (REPO_ROOT / "package.json").exists()


def test_readme_states_the_version_rule():
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert "plugin.yaml" in readme and "is canonical" in readme, (
        "README must say which file owns the version when packages drift"
    )
