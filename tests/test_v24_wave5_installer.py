"""Wave 5.1 — Atomic Windows Stage-and-Swap Installer, SHA-256 Manifest Verification & Safe Uninstall tests.

All tests execute strictly against pytest ``tmp_path`` directories and NEVER touch the
real user ``$HERMES_HOME``.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from _kit import REPO_ROOT, load

path_utils = load("path_utils")

INSTALL_SCRIPT = REPO_ROOT / "scripts" / "install.py"
UNINSTALL_SCRIPT = REPO_ROOT / "scripts" / "uninstall.py"


def _load_script_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _run_script(script: Path, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    run_env = dict(os.environ) if env is None else dict(env)
    run_env["PYTHONUTF8"] = "1"
    return subprocess.run(
        [sys.executable, str(script), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=run_env,
        check=False,
    )


# ---------------------------------------------------------------------------
# 1. Unified hermes_home() parity with path_utils.hermes_home()
# ---------------------------------------------------------------------------
@pytest.mark.skipif(os.name != "nt", reason="monkeypatching os.name breaks pathlib on POSIX; Windows layout is Windows-only")
def test_hermes_home_matches_path_utils_across_windows_and_posix(tmp_path, monkeypatch):
    inst = _load_script_module("install_mod_hh", INSTALL_SCRIPT)
    fake_home = tmp_path / "user_home"
    fake_local = tmp_path / "LocalAppData"
    fake_home.mkdir()
    fake_local.mkdir()

    monkeypatch.delenv("HERMES_HOME", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(fake_local))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))

    # Fresh Windows env: neither %LOCALAPPDATA%\hermes nor ~/.hermes exists -> defaults to %LOCALAPPDATA%\hermes
    monkeypatch.setattr(inst.os, "name", "nt")
    monkeypatch.setattr(path_utils.os, "name", "nt")
    assert inst.hermes_home() == fake_local / "hermes"
    assert inst.hermes_home() == path_utils.hermes_home()

    # Fallback: ~/.hermes exists, %LOCALAPPDATA%\hermes does not -> both return ~/.hermes
    (fake_home / ".hermes").mkdir()
    assert inst.hermes_home() == fake_home / ".hermes"
    assert inst.hermes_home() == path_utils.hermes_home()

    # Both exist on Windows -> %LOCALAPPDATA%\hermes wins in both
    (fake_local / "hermes").mkdir()
    assert inst.hermes_home() == fake_local / "hermes"
    assert inst.hermes_home() == path_utils.hermes_home()

    # HERMES_HOME env override wins over LOCALAPPDATA
    env_target = tmp_path / "custom_env_hermes"
    monkeypatch.setenv("HERMES_HOME", str(env_target))
    assert inst.hermes_home() == env_target
    assert inst.hermes_home() == path_utils.hermes_home()

    # Explicit CLI --hermes-home override wins over HERMES_HOME
    cli_target = tmp_path / "cli_override_hermes"
    assert inst.hermes_home(str(cli_target)) == cli_target

    # POSIX layout ignores LOCALAPPDATA when HERMES_HOME is unset
    monkeypatch.delenv("HERMES_HOME", raising=False)
    monkeypatch.setattr(inst.os, "name", "posix")
    monkeypatch.setattr(path_utils.os, "name", "posix")
    assert inst.hermes_home() == fake_home / ".hermes"
    assert inst.hermes_home() == path_utils.hermes_home()


# ---------------------------------------------------------------------------
# 2. Fresh install -> manifests, config allow_gateway_injection, --verify exits 0
# ---------------------------------------------------------------------------
def test_fresh_install_writes_manifests_enables_gateway_injection_and_verifies_zero(tmp_path):
    home = tmp_path / "hermes_fresh"

    proc_inst = _run_script(INSTALL_SCRIPT, "--hermes-home", str(home))
    assert proc_inst.returncode == 0, f"install failed:\n{proc_inst.stdout}\n{proc_inst.stderr}"

    plugin_dst = home / "plugins" / "hermes-swarm"
    desktop_dst = home / "desktop-plugins" / "hermes-swarm"
    skills_root = home / "skills"

    # Verify .install-manifest.json exists and has valid schema + SHA-256 hashes for plugin (incl. bundled skills) and desktop
    expected_targets = [
        plugin_dst,
        desktop_dst,
    ]
    for target in expected_targets:
        mpath = target / ".install-manifest.json"
        assert mpath.is_file(), f"missing manifest in {target}"
        mdata = json.loads(mpath.read_text(encoding="utf-8"))
        assert mdata["version"]
        assert mdata["installed_at_utc"].endswith("Z")
        assert mdata["source_dir"]
        assert isinstance(mdata["files"], dict) and len(mdata["files"]) > 0
        assert "partial_locked" not in mdata
        for rel, expected_hash in mdata["files"].items():
            fpath = target / Path(*rel.split("/"))
            assert fpath.is_file(), f"manifest file missing on disk: {fpath}"
            assert len(expected_hash) == 64
            assert _sha256(fpath) == expected_hash

    # Bundled skills live inside plugins/hermes-swarm/skills/ (registered via ctx.register_skill as
    # hermes-swarm:swarm / hermes-swarm:swarm-cooperation) and must NOT be duplicated into
    # $HERMES_HOME/skills/, where bare `swarm` shadows the `/swarm` plugin slash command.
    assert (plugin_dst / "skills" / "swarm" / "SKILL.md").is_file()
    assert (plugin_dst / "skills" / "swarm-cooperation" / "SKILL.md").is_file()
    assert not (skills_root / "swarm").exists()
    assert not (skills_root / "swarm-cooperation").exists()

    # Excluded dev/test/build files must NOT be copied into installed dirs
    assert not (plugin_dst / "tests").exists()
    assert not (plugin_dst / ".pytest_cache").exists()
    assert not (desktop_dst / "src").exists()
    assert not (desktop_dst / "build.mjs").exists()
    assert not list((home / "plugins").glob(".hermes-swarm.staging-*"))
    assert not list((home / "plugins").glob("hermes-swarm.old-*"))

    # config.yaml enables hermes-swarm AND sets plugins.entries.hermes-swarm.allow_gateway_injection: true
    cfg = yaml.safe_load((home / "config.yaml").read_text(encoding="utf-8"))
    assert "hermes-swarm" in cfg["plugins"]["enabled"]
    assert cfg["plugins"]["entries"]["hermes-swarm"]["allow_gateway_injection"] is True

    # Standalone --verify exits 0
    proc_ver = _run_script(INSTALL_SCRIPT, "--verify", "--hermes-home", str(home))
    assert proc_ver.returncode == 0, f"verify failed:\n{proc_ver.stdout}\n{proc_ver.stderr}"
    assert "verify: OK" in proc_ver.stdout

    # Re-running install is idempotent on config.yaml
    proc_re = _run_script(INSTALL_SCRIPT, "--hermes-home", str(home))
    assert proc_re.returncode == 0
    assert "already in the requested state" in proc_re.stdout


# ---------------------------------------------------------------------------
# 3. Single-byte mutation of plugin.js or Python module causes --verify to FAIL
# ---------------------------------------------------------------------------
def test_single_byte_mutation_fails_verify_and_names_mismatched_file(tmp_path):
    home = tmp_path / "hermes_tamper"
    proc_inst = _run_script(INSTALL_SCRIPT, "--verify", "--hermes-home", str(home))
    assert proc_inst.returncode == 0, f"setup install failed:\n{proc_inst.stdout}\n{proc_inst.stderr}"

    # Mutate 1 byte of desktop plugin.js
    pjs = home / "desktop-plugins" / "hermes-swarm" / "plugin.js"
    orig_pjs = pjs.read_bytes()
    flipped_byte = bytes([orig_pjs[0] ^ 0x01])
    pjs.write_bytes(flipped_byte + orig_pjs[1:])

    proc_bad_js = _run_script(INSTALL_SCRIPT, "--verify", "--hermes-home", str(home))
    assert proc_bad_js.returncode == 1
    assert "verify: FAILED" in proc_bad_js.stdout
    assert "plugin.js" in proc_bad_js.stdout
    assert "SHA-256 mismatch" in proc_bad_js.stdout

    # Restore plugin.js and mutate 1 byte of a nested Python module (dashboard/plugin_api.py)
    pjs.write_bytes(orig_pjs)
    py_file = home / "plugins" / "hermes-swarm" / "dashboard" / "plugin_api.py"
    orig_py = py_file.read_bytes()
    py_file.write_bytes(orig_py + b" ")

    proc_bad_py = _run_script(INSTALL_SCRIPT, "--verify", "--hermes-home", str(home))
    assert proc_bad_py.returncode == 1
    assert "verify: FAILED" in proc_bad_py.stdout
    assert "dashboard/plugin_api.py" in proc_bad_py.stdout
    assert "SHA-256 mismatch" in proc_bad_py.stdout

    # Restoring makes --verify pass again
    py_file.write_bytes(orig_py)
    proc_ok = _run_script(INSTALL_SCRIPT, "--verify", "--hermes-home", str(home))
    assert proc_ok.returncode == 0, f"expected clean verify:\n{proc_ok.stdout}\n{proc_ok.stderr}"


# ---------------------------------------------------------------------------
# 4. --verify checks allow_gateway_injection, version lockstep & namespace collisions
# ---------------------------------------------------------------------------
def test_verify_enforces_gateway_injection_version_lockstep_and_namespaces(tmp_path):
    home = tmp_path / "hermes_gates"
    assert _run_script(INSTALL_SCRIPT, "--verify", "--hermes-home", str(home)).returncode == 0

    cfg_path = home / "config.yaml"
    orig_cfg = cfg_path.read_text(encoding="utf-8")

    # (a) Missing / false allow_gateway_injection fails --verify
    cfg_path.write_text("plugins:\n  enabled:\n    - hermes-swarm\n", encoding="utf-8")
    proc_agi = _run_script(INSTALL_SCRIPT, "--verify", "--hermes-home", str(home))
    assert proc_agi.returncode == 1
    assert "allow_gateway_injection" in proc_agi.stdout
    cfg_path.write_text(orig_cfg, encoding="utf-8")

    # (b) Colliding bridge plugin manifest in same home fails --verify via check_tool_namespaces.py
    bridge_manifest = home / "plugins" / "antigravity-hermes-bridge" / "plugin.yaml"
    bridge_manifest.parent.mkdir(parents=True, exist_ok=True)
    bridge_manifest.write_text("name: antigravity-hermes-bridge\nprovides_tools:\n  - swarm_post\n  - hive_post\n", encoding="utf-8")
    proc_ns_bad = _run_script(INSTALL_SCRIPT, "--verify", "--hermes-home", str(home))
    assert proc_ns_bad.returncode == 1
    assert "collision" in proc_ns_bad.stdout.lower()

    # Disjoint bridge plugin passes --verify
    bridge_manifest.write_text("name: antigravity-hermes-bridge\nprovides_tools:\n  - swarm_post\n  - swarm_read\n", encoding="utf-8")
    proc_ns_ok = _run_script(INSTALL_SCRIPT, "--verify", "--hermes-home", str(home))
    assert proc_ns_ok.returncode == 0, f"expected disjoint namespace pass:\n{proc_ns_ok.stdout}\n{proc_ns_ok.stderr}"

    # (c) Skill version drift inside bundled plugin skills fails --verify (derive canonical version, never hardcode it)
    skill_md = home / "plugins" / "hermes-swarm" / "skills" / "swarm" / "SKILL.md"
    orig_skill = skill_md.read_text(encoding="utf-8")
    declared = re.search(r'^version:\s*"([^"]+)"', orig_skill, re.MULTILINE)
    assert declared is not None, "installed skill declares no version"
    skill_md.write_text(
        orig_skill.replace(f'version: "{declared.group(1)}"', 'version: "99.0.0"', 1),
        encoding="utf-8",
    )
    proc_ver = _run_script(INSTALL_SCRIPT, "--verify", "--hermes-home", str(home))
    assert proc_ver.returncode == 1
    assert "version mismatch" in proc_ver.stdout
    skill_md.write_text(orig_skill, encoding="utf-8")

    # (d) Legacy duplicate skill copy under $HERMES_HOME/skills/swarm fails --verify and is reaped on reinstall,
    # while unrelated user skills in $HERMES_HOME/skills/ are left untouched.
    legacy_dup = home / "skills" / "swarm"
    legacy_dup.mkdir(parents=True, exist_ok=True)
    (legacy_dup / "SKILL.md").write_text("---\nname: swarm\n---\nuses hive_scope\n", encoding="utf-8")
    custom_skill = home / "skills" / "my-custom-skill"
    custom_skill.mkdir(parents=True, exist_ok=True)
    (custom_skill / "SKILL.md").write_text("---\nname: my-custom-skill\n---\nuser skill\n", encoding="utf-8")
    proc_dup = _run_script(INSTALL_SCRIPT, "--verify", "--hermes-home", str(home))
    assert proc_dup.returncode == 1
    assert "duplicate legacy skill" in proc_dup.stdout.lower()

    proc_fix = _run_script(INSTALL_SCRIPT, "--verify", "--hermes-home", str(home))
    # --verify alone does not delete the legacy duplicate; a normal install reaps it.
    assert proc_fix.returncode == 1
    proc_reinstall = _run_script(INSTALL_SCRIPT, "--hermes-home", str(home))
    assert proc_reinstall.returncode == 0, proc_reinstall.stdout + proc_reinstall.stderr
    assert not legacy_dup.exists()
    assert (custom_skill / "SKILL.md").is_file()
    assert _run_script(INSTALL_SCRIPT, "--verify", "--hermes-home", str(home)).returncode == 0


# ---------------------------------------------------------------------------
# 5. Recursive subpackage support (Wave 3 _bus/, _tools/, _hooks/, etc.)
# ---------------------------------------------------------------------------
def test_recursive_subpackages_copied_manifested_and_verified(tmp_path):
    inst = _load_script_module("install_mod_subpkg", INSTALL_SCRIPT)
    src = tmp_path / "fake_plugin_src"
    dst = tmp_path / "installed_plugin"

    # Build nested Wave 3 subpackages + ignored caches/tests
    subpkg_files = {
        "plugin.yaml": 'name: hermes-swarm\nversion: "23.0.0"\n',
        "__init__.py": "VERSION = '23.0.0'\n",
        "_bus/__init__.py": "",
        "_bus/pool.py": "POOL = True\n",
        "_tools/common.py": "CTX = 1\n",
        "_runner/worktrees.py": "WT = 1\n",
        "_board/projection.py": "PROJ = 1\n",
        "_hooks/pre_tool.py": "HOOK = 1\n",
        "_guard/shell_lex.py": "LEX = 1\n",
        "dashboard/plugin_api.py": "API = 1\n",
    }
    for rel, body in subpkg_files.items():
        p = src / Path(*rel.split("/"))
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")

    # Ignored artifacts that must NEVER be copied or hashed
    for ignored_rel in (
        "__pycache__/pool.cpython-311.pyc",
        "_bus/__pycache__/pool.cpython-311.pyc",
        "tests/test_dummy.py",
        ".pytest_cache/README.md",
        "swarm_bus.db",
    ):
        ip = src / Path(*ignored_rel.split("/"))
        ip.parent.mkdir(parents=True, exist_ok=True)
        ip.write_text("ignore me", encoding="utf-8")

    locked = inst.copy_tree(src, dst, dry=False)
    assert locked == []

    mdata = json.loads((dst / ".install-manifest.json").read_text(encoding="utf-8"))
    assert set(mdata["files"].keys()) == set(subpkg_files.keys())
    assert not (dst / "tests").exists()
    assert not (dst / "__pycache__").exists()
    assert not (dst / "_bus" / "__pycache__").exists()
    assert not (dst / ".pytest_cache").exists()
    assert not (dst / "swarm_bus.db").exists()

    issues: list[str] = []
    verified = inst._verify_target_tree(dst, src, "plugin", issues)
    assert issues == [] and verified == len(subpkg_files)

    # Mutate 1 byte inside nested _bus/pool.py -> caught immediately
    (dst / "_bus" / "pool.py").write_text("POOL = False\n", encoding="utf-8")
    issues2: list[str] = []
    inst._verify_target_tree(dst, src, "plugin", issues2)
    assert any("_bus/pool.py" in i for i in issues2)


# ---------------------------------------------------------------------------
# 6. Simulated Windows file lock -> zero pre-deletion, siblings intact, exit 3
# ---------------------------------------------------------------------------
def test_simulated_windows_file_lock_keeps_siblings_intact_and_exits_3(tmp_path, monkeypatch, capsys):
    inst = _load_script_module("install_mod_lock", INSTALL_SCRIPT)
    home = tmp_path / "hermes_locked"

    # Initial clean install
    assert inst.main(["--hermes-home", str(home)]) == 0
    plugin_dst = home / "plugins" / "hermes-swarm"
    locked_target = plugin_dst / "board_state.py"
    sibling_existing = plugin_dst / "policies.py"
    extra_sibling = plugin_dst / "keep_existing_sibling.py"
    extra_sibling.write_text("# must survive partial lock without pre-deletion\n", encoding="utf-8")

    orig_locked_bytes = locked_target.read_bytes()
    orig_rename = os.rename
    orig_replace = os.replace
    orig_unlink = Path.unlink
    deleted_targets: list[Path] = []

    def _fake_rename(src_p, dst_p, *a, **kw):
        # Simulate Windows holding open directory handle on plugins/hermes-swarm
        if Path(src_p).resolve() == plugin_dst.resolve():
            raise PermissionError(13, "The process cannot access the file because it is being used by another process")
        return orig_rename(src_p, dst_p, *a, **kw)

    def _fake_replace(src_p, dst_p, *a, **kw):
        # Simulate Windows holding an exclusive lock on board_state.py
        if Path(dst_p).resolve() == locked_target.resolve():
            raise PermissionError(13, "WinError 32: file locked by running gateway")
        return orig_replace(src_p, dst_p, *a, **kw)

    def _spy_unlink(self: Path, *a, **kw):
        if self.parent == plugin_dst and not self.name.endswith(f".new-{os.getpid()}"):
            deleted_targets.append(self)
        return orig_unlink(self, *a, **kw)

    monkeypatch.setattr(inst.os, "rename", _fake_rename)
    monkeypatch.setattr(inst.os, "replace", _fake_replace)
    monkeypatch.setattr(Path, "unlink", _spy_unlink)

    rc = inst.main(["--hermes-home", str(home)])
    captured = capsys.readouterr()

    assert rc == inst.EXIT_PARTIAL_LOCKED == 3
    assert "board_state.py" in captured.err
    assert "PARTIAL_LOCKED" in captured.err

    # ZERO pre-deletion of unlocked existing files or obsolete siblings when locked!
    assert deleted_targets == []
    assert sibling_existing.is_file()
    assert extra_sibling.is_file()
    assert locked_target.read_bytes() == orig_locked_bytes

    # Staging dir and .new-<pid> temp files are cleaned up
    assert not list((home / "plugins").glob(".hermes-swarm.staging-*"))
    assert not list(plugin_dst.rglob(f"*.new-{os.getpid()}"))

    # Manifest records partial_locked and --verify refuses to pass
    mdata = json.loads((plugin_dst / ".install-manifest.json").read_text(encoding="utf-8"))
    assert "board_state.py" in mdata.get("partial_locked", [])
    assert inst.verify_install(home) == 1


# ---------------------------------------------------------------------------
# 7. Config editing preserves YAML comments, handles entries variants & rollback
# ---------------------------------------------------------------------------
def test_config_patch_preserves_comments_sets_gateway_injection_and_rolls_back(tmp_path, monkeypatch):
    inst = _load_script_module("install_mod_cfg", INSTALL_SCRIPT)

    # Variant A: Rich commented config with existing entry + allow_gateway_injection: false
    cfg_a = (
        "# Top comment\n"
        "model: gpt-5 # inline model comment\n"
        "plugins:\n"
        "  # Plugin list comment\n"
        "  enabled:\n"
        "    - other-plugin\n"
        "  disabled:\n"
        "    - hermes-swarm\n"
        "  entries:\n"
        "    other-plugin:\n"
        "      flag: 1\n"
        "    hermes-swarm:\n"
        "      activation_mode: explicit # keep custom config\n"
        "      allow_gateway_injection: false # upgrade me\n"
        "\n"
        "# Next section comment\n"
        "gateway:\n"
        "  port: 8080\n"
    )
    out_a = inst.enable_plugin(cfg_a)
    parsed_a = yaml.safe_load(out_a)
    assert "hermes-swarm" in parsed_a["plugins"]["enabled"]
    assert "hermes-swarm" not in (parsed_a["plugins"].get("disabled") or [])
    assert parsed_a["plugins"]["entries"]["hermes-swarm"]["allow_gateway_injection"] is True
    assert parsed_a["plugins"]["entries"]["hermes-swarm"]["activation_mode"] == "explicit"
    assert parsed_a["plugins"]["entries"]["other-plugin"]["flag"] == 1
    assert parsed_a["gateway"]["port"] == 8080
    for comment in ("# Top comment", "# inline model comment", "# Plugin list comment", "# keep custom config", "# upgrade me", "# Next section comment"):
        assert comment in out_a
    # Idempotent on second call
    assert inst.enable_plugin(out_a) == out_a

    # Variant B: Inline empty entries: {}
    cfg_b = "plugins:\n  enabled: [foo]\n  entries: {}\n"
    out_b = inst.enable_plugin(cfg_b)
    parsed_b = yaml.safe_load(out_b)
    assert parsed_b["plugins"]["enabled"] == ["foo", "hermes-swarm"]
    assert parsed_b["plugins"]["entries"]["hermes-swarm"]["allow_gateway_injection"] is True

    # Variant C: Backup rollback when post-write validation fails
    home_rb = tmp_path / "hermes_rb"
    home_rb.mkdir()
    orig_text = "# original\nplugins:\n  enabled: []\n"
    (home_rb / "config.yaml").write_text(orig_text, encoding="utf-8")

    real_safe_load = inst.yaml.safe_load
    calls = {"n": 0}

    def _fail_second_load(s):
        calls["n"] += 1
        if calls["n"] >= 2:
            raise yaml.YAMLError("simulated write corruption")
        return real_safe_load(s)

    monkeypatch.setattr(inst.yaml, "safe_load", _fail_second_load)
    with pytest.raises(SystemExit):
        inst.patch_config(home_rb, enable=True, dry=False)
    assert (home_rb / "config.yaml").read_text(encoding="utf-8") == orig_text


# ---------------------------------------------------------------------------
# 8. Hardened --uninstall: read-only files, comment preservation, locked exit 3
# ---------------------------------------------------------------------------
def test_uninstall_removes_readonly_files_preserves_comments_and_reports_locks(tmp_path, monkeypatch):
    home = tmp_path / "hermes_uninstall"
    home.mkdir()
    commented_cfg = (
        "# User Hermes config\n"
        "plugins:\n"
        "  enabled:\n"
        "    - keep-me\n"
        "  disabled: []\n"
    )
    (home / "config.yaml").write_text(commented_cfg, encoding="utf-8")

    assert _run_script(INSTALL_SCRIPT, "--verify", "--hermes-home", str(home)).returncode == 0

    # Mark several installed files read-only (Windows FILE_ATTRIBUTE_READONLY)
    ro_files = [
        home / "plugins" / "hermes-swarm" / "dashboard" / "plugin_api.py",
        home / "desktop-plugins" / "hermes-swarm" / "plugin.js",
        home / "plugins" / "hermes-swarm" / "skills" / "swarm" / "SKILL.md",
    ]
    for rf in ro_files:
        assert rf.is_file()
        os.chmod(rf, stat.S_IREAD)

    proc_un = _run_script(UNINSTALL_SCRIPT, "--hermes-home", str(home))
    assert proc_un.returncode == 0, f"uninstall failed:\n{proc_un.stdout}\n{proc_un.stderr}"
    assert not (home / "plugins" / "hermes-swarm").exists()
    assert not (home / "desktop-plugins" / "hermes-swarm").exists()
    assert not (home / "skills" / "swarm").exists()
    assert not (home / "skills" / "swarm-cooperation").exists()

    after_cfg_text = (home / "config.yaml").read_text(encoding="utf-8")
    assert "# User Hermes config" in after_cfg_text
    after_cfg = yaml.safe_load(after_cfg_text)
    assert "hermes-swarm" not in (after_cfg["plugins"].get("enabled") or [])
    assert "keep-me" in (after_cfg["plugins"].get("enabled") or [])
    assert "hermes-swarm" in (after_cfg["plugins"].get("disabled") or [])

    # Simulated locked file during uninstall reports exit 3 and never crashes, and the
    # plugin stays ENABLED while any installed file survives (OPS-07).
    if os.name != "nt":
        return
    inst = _load_script_module("install_mod_un_lock", INSTALL_SCRIPT)
    uninst = _load_script_module("uninstall_mod_un_lock", UNINSTALL_SCRIPT)
    home_locked = tmp_path / "hermes_un_locked"
    assert inst.main(["--hermes-home", str(home_locked)]) == 0
    locked_js = home_locked / "desktop-plugins" / "hermes-swarm" / "plugin.js"

    # Directly exercise the lock-tolerant removal path with a real PermissionError: the
    # targets detach into a quarantine, the delete leaves the held file there, and the
    # run reports exit 3 without leaving a half-removed live tree.
    orig_shutil_unlink = inst.shutil.os.unlink

    def _fail_unlink_locked(p, *a, **kw):
        # Match by name so the held file stays held after the tree is detached into
        # the quarantine (the live path no longer exists at delete time).
        if Path(p).name == "plugin.js":
            raise PermissionError(13, "WinError 32: file locked by Hermes Desktop")
        return orig_shutil_unlink(p, *a, **kw)

    monkeypatch.setattr(inst.shutil.os, "unlink", _fail_unlink_locked)
    monkeypatch.setattr(uninst, "install", inst)

    rc_un = uninst.main(["--hermes-home", str(home_locked)])
    assert rc_un == inst.EXIT_PARTIAL_LOCKED == 3
    assert not (home_locked / "plugins" / "hermes-swarm").exists()
    assert not (home_locked / "desktop-plugins" / "hermes-swarm").exists()
    # The held file survives inside the quarantine, not in the live path.
    residue = list((home_locked / uninst.QUARANTINE_NAME).rglob("plugin.js"))
    assert len(residue) == 1, f"expected one quarantined plugin.js, got {residue}"
    assert (home_locked / uninst.JOURNAL_NAME).is_file()

    # Once the handle is released, a plain re-run finishes the removal.
    monkeypatch.setattr(inst.shutil.os, "unlink", orig_shutil_unlink)
    rc_retry = uninst.main(["--hermes-home", str(home_locked)])
    assert rc_retry == 0
    assert not (home_locked / uninst.QUARANTINE_NAME).exists()
    assert not (home_locked / uninst.JOURNAL_NAME).exists()


# ---------------------------------------------------------------------------
# 9. Dry-run & minimal config.yaml contract (matches test_v23 installer contract)
# ---------------------------------------------------------------------------
def test_dry_run_touches_nothing_and_minimal_config_contract(tmp_path):
    home = tmp_path / "hermes_dry"
    home.mkdir()
    (home / "config.yaml").write_text("plugins:\n  enabled: []\n", encoding="utf-8")

    # Install --dry-run touches nothing
    proc_dry = _run_script(INSTALL_SCRIPT, "--dry-run", "--hermes-home", str(home))
    assert proc_dry.returncode == 0, f"dry-run failed:\n{proc_dry.stdout}\n{proc_dry.stderr}"
    assert not (home / "plugins").exists()
    assert not (home / "desktop-plugins").exists()
    assert (home / "config.yaml").read_text(encoding="utf-8") == "plugins:\n  enabled: []\n"

    # Full install --verify on minimal config.yaml
    proc_inst = _run_script(INSTALL_SCRIPT, "--verify", "--hermes-home", str(home))
    assert proc_inst.returncode == 0, f"install --verify failed:\n{proc_inst.stdout}\n{proc_inst.stderr}"
    assert (home / "plugins" / "hermes-swarm" / "plugin.yaml").is_file()
    assert (home / "desktop-plugins" / "hermes-swarm" / "plugin.js").is_file()
    cfg1 = yaml.safe_load((home / "config.yaml").read_text(encoding="utf-8"))
    assert "hermes-swarm" in ((cfg1.get("plugins") or {}).get("enabled") or [])
    assert cfg1["plugins"]["entries"]["hermes-swarm"]["allow_gateway_injection"] is True

    # Uninstall --dry-run touches nothing
    proc_un_dry = _run_script(UNINSTALL_SCRIPT, "--dry-run", "--hermes-home", str(home))
    assert proc_un_dry.returncode == 0
    assert (home / "plugins" / "hermes-swarm" / "plugin.yaml").is_file()

    # Real uninstall cleans up everything
    proc_un = _run_script(UNINSTALL_SCRIPT, "--hermes-home", str(home))
    assert proc_un.returncode == 0
    assert not (home / "plugins" / "hermes-swarm").exists()
    assert not (home / "desktop-plugins" / "hermes-swarm").exists()
    cfg2 = yaml.safe_load((home / "config.yaml").read_text(encoding="utf-8"))
    assert "hermes-swarm" not in ((cfg2.get("plugins") or {}).get("enabled") or [])

