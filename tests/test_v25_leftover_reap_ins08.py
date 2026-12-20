"""Wave 5 replacement for INS-08 leftover reap tests — tests ``scripts/dev-link.py``.

Verifies that contributor dev-link safely:
- links ``$HERMES_HOME/plugins/hermes-swarm -> <repo-root>`` (symlink or Windows junction);
- cleans stale legacy manual ``desktop-plugins/hermes-swarm`` and bundled ``skills/swarm*`` copies;
- leaves unrelated user skills untouched;
- never touches ``$HERMES_HOME/plugin-data/``;
- refuses to delete a non-link plugin directory on ``--unlink``;
- unlinks cleanly without deleting repository files.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DEV_LINK = REPO_ROOT / "scripts" / "dev-link.py"
ID = "hermes-swarm"


def _run_dev_link(*args: str, home: Path) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["HERMES_HOME"] = str(home)
    return subprocess.run(
        [sys.executable, str(DEV_LINK), *args, "--hermes-home", str(home)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        check=False,
        timeout=120,
    )


def test_dev_link_cleans_legacy_desktop_and_bundled_skills_preserves_data(tmp_path):
    home = tmp_path / "home"
    # Seed legacy manual desktop copy and legacy bundled skills.
    legacy_desktop = home / "desktop-plugins" / ID
    legacy_desktop.mkdir(parents=True, exist_ok=True)
    (legacy_desktop / "plugin.js").write_text("// legacy desktop copy\n", encoding="utf-8")

    for skill in ("swarm", "swarm-cooperation"):
        sp = home / "skills" / skill
        sp.mkdir(parents=True, exist_ok=True)
        (sp / "SKILL.md").write_text(f"---\nname: {skill}\n---\nlegacy\n", encoding="utf-8")

    # Seed an unrelated user skill that must NEVER be removed.
    user_skill = home / "skills" / "custom-user-skill"
    user_skill.mkdir(parents=True, exist_ok=True)
    (user_skill / "SKILL.md").write_text("---\nname: custom-user-skill\n---\nkeep\n", encoding="utf-8")

    # Seed persistent plugin-data that must NEVER be touched.
    data_file = home / "plugin-data" / "swarm-bus" / "swarm_bus.db"
    data_file.parent.mkdir(parents=True, exist_ok=True)
    data_file.write_bytes(b"bus-canary")

    linked = _run_dev_link("--link", "--no-enable", home=home)
    assert linked.returncode == 0, linked.stdout + linked.stderr
    assert not legacy_desktop.exists(), "legacy desktop-plugins copy must be cleaned"
    assert not (home / "skills" / "swarm").exists(), "legacy bundled swarm skill must be cleaned"
    assert not (home / "skills" / "swarm-cooperation").exists(), "legacy bundled swarm-cooperation skill must be cleaned"
    assert (user_skill / "SKILL.md").is_file(), "unrelated user skill must survive"
    assert data_file.is_file() and data_file.read_bytes() == b"bus-canary"

    verified = _run_dev_link("--verify", home=home)
    assert verified.returncode == 0, verified.stdout + verified.stderr

    unlinked = _run_dev_link("--unlink", home=home)
    assert unlinked.returncode == 0, unlinked.stdout + unlinked.stderr
    assert not (home / "plugins" / ID).exists()
    assert data_file.is_file() and data_file.read_bytes() == b"bus-canary"
    assert (REPO_ROOT / "plugin.yaml").is_file(), "repo root must never be deleted on unlink"


def test_dev_link_leaves_unmatched_skill_with_same_dirname_alone(tmp_path):
    home = tmp_path / "home_custom"
    sp = home / "skills" / "swarm"
    sp.mkdir(parents=True, exist_ok=True)
    (sp / "SKILL.md").write_text("---\nname: my-personal-swarm\n---\ncustom\n", encoding="utf-8")

    linked = _run_dev_link("--link", "--no-enable", home=home)
    assert linked.returncode == 0, linked.stdout + linked.stderr
    assert (sp / "SKILL.md").is_file(), "non-matching skill directory must not be deleted"
    _run_dev_link("--unlink", home=home)


def test_dev_link_unlink_refuses_real_directory(tmp_path):
    home = tmp_path / "home_real"
    real = home / "plugins" / ID
    real.mkdir(parents=True, exist_ok=True)
    (real / "sentinel.txt").write_text("do-not-delete", encoding="utf-8")

    proc = _run_dev_link("--unlink", home=home)
    assert proc.returncode == 1
    assert (real / "sentinel.txt").is_file()
