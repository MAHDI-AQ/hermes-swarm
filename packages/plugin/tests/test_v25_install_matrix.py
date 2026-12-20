"""V25.3 — installer proof on real OS behavior (fresh, idempotent, upgrade, uninstall,
path shapes) plus a REAL Windows locked-file upgrade/uninstall proof.

Everything runs through ``scripts/install.py`` / ``scripts/uninstall.py`` as a
subprocess against a throwaway ``--hermes-home`` inside ``tmp_path``. The real
``$HERMES_HOME`` is never read or written: ``HERMES_HOME`` is stripped from the
child environment and every invocation passes an explicit ``--hermes-home`` that
this module asserts lives under the pytest temp root.

The lock cases are not simulated. A genuine ``open()`` handle is held on an
installed file while the installer runs as a separate process:

* Windows opens files without ``FILE_SHARE_DELETE``, so the open handle makes
  ``MoveFileEx`` fail for both the directory rename and the per-file
  ``os.replace`` — the installer must fall back to stage-then-replace, leave
  every sibling byte-identical, name the locked file and exit 3.
* POSIX ``rename(2)``/``unlink(2)`` ignore open handles, so the same scenario
  must succeed. That test is the control that proves the Windows one is a real
  platform effect rather than a mocked one.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
INSTALL = REPO_ROOT / "scripts" / "install.py"
UNINSTALL = REPO_ROOT / "scripts" / "uninstall.py"
PLUGIN_SRC = REPO_ROOT / "packages" / "plugin"
DESKTOP_SRC = REPO_ROOT / "packages" / "desktop"

ID = "hermes-swarm"
MANIFEST = ".install-manifest.json"
EXIT_PARTIAL_LOCKED = 3
SUBPROCESS_TIMEOUT = 300

# Files the installer contractually never copies into an install.
NEVER_INSTALLED_DIRS = ("__pycache__", "tests", "src", ".pytest_cache")


# --------------------------------------------------------------------------- helpers


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _child_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k != "HERMES_HOME"}
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["HERMES_DISABLE_LAZY_INSTALLS"] = "1"
    return env


def _run(script: Path, *args: str) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        [sys.executable, str(script), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=_child_env(),
        cwd=str(REPO_ROOT),
        timeout=SUBPROCESS_TIMEOUT,
        check=False,
    )
    return proc


def _install(home: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    return _run(INSTALL, *extra, "--hermes-home", str(home))


def _uninstall(home: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    return _run(UNINSTALL, *extra, "--hermes-home", str(home))


def _home(tmp_path: Path, name: str = "hermes") -> Path:
    """A throwaway ``$HERMES_HOME`` that provably never leaves ``tmp_path``."""
    home = tmp_path / name
    resolved_home = home.resolve()
    resolved_tmp = tmp_path.resolve()
    assert resolved_home != resolved_tmp and resolved_tmp in resolved_home.parents, (
        f"refusing to operate outside the pytest temp root: {resolved_home}"
    )
    return home


def _tree_hashes(root: Path) -> dict[str, str]:
    """``{posix_relpath: sha256}`` for every regular file under *root*."""
    return {p.relative_to(root).as_posix(): _sha256(p) for p in sorted(root.rglob("*")) if p.is_file()}


def _manifest(target: Path) -> dict:
    return json.loads((target / MANIFEST).read_text(encoding="utf-8"))


def _leftovers(home: Path) -> list[str]:
    """Staging / swap / in-place temp artifacts that must never survive a run."""
    patterns = (".*.staging-*", "*.old-*", "*.new-*")
    found: list[str] = []
    for sub in ("plugins", "desktop-plugins", "skills"):
        base = home / sub
        if not base.is_dir():
            continue
        for pattern in patterns:
            found.extend(str(p) for p in base.rglob(pattern))
    return found


def _assert_clean(home: Path) -> None:
    assert _leftovers(home) == [], f"temp artifacts survived: {_leftovers(home)}"


def _repo_fingerprint() -> str:
    """Cheap stat fingerprint of the source trees the installer copies from."""
    h = hashlib.sha256()
    for root in (PLUGIN_SRC, DESKTOP_SRC):
        for path in sorted(root.rglob("*")):
            if not path.is_file() or "__pycache__" in path.parts:
                continue
            st = path.stat()
            h.update(f"{path.relative_to(REPO_ROOT).as_posix()}:{st.st_mtime_ns}:{st.st_size}\n".encode("utf-8"))
    return h.hexdigest()


def _wait_for_quiet_repo(timeout: float = 6.0) -> str:
    """Wait until the working tree stops changing.

    These tests compare an install against the live repo, so a concurrent editor
    (another agent, a watcher, a build) can land a write between the copy and the
    comparison. Waiting for a stable fingerprint keeps that from being reported
    as an installer failure without hiding anything: a quiet tree that still
    fails is a real failure.
    """
    deadline = time.monotonic() + timeout
    previous = _repo_fingerprint()
    while time.monotonic() < deadline:
        time.sleep(0.25)
        current = _repo_fingerprint()
        if current == previous:
            return current
        previous = current
    return previous


def _verify_only(home: Path, attempts: int = 3) -> subprocess.CompletedProcess[str]:
    """``--verify`` with the same repo-drift retry: never installs, never hides a failure."""
    proc = _install(home, "--verify")
    for _ in range(attempts - 1):
        if proc.returncode == 0:
            return proc
        fingerprint = _repo_fingerprint()
        _wait_for_quiet_repo()
        if fingerprint == _repo_fingerprint():
            return proc  # stable tree, genuine failure — surface it
        proc = _install(home, "--verify")
    return proc


def _install_verify(home: Path, attempts: int = 3) -> subprocess.CompletedProcess[str]:
    """Install and verify in one process; retry only when the repo mutated underneath."""
    proc = _install(home, "--verify")
    for _ in range(attempts - 1):
        if proc.returncode == 0:
            return proc
        fingerprint = _repo_fingerprint()
        _wait_for_quiet_repo()
        if fingerprint == _repo_fingerprint():
            return proc  # stable tree, genuine failure — surface it
        _install(home)  # refresh the copy, then verify again
        proc = _install(home, "--verify")
    return proc


def _repo_version() -> str:
    data = yaml.safe_load((PLUGIN_SRC / "plugin.yaml").read_text(encoding="utf-8")) or {}
    return str(data.get("version") or "")


def _assert_repo_parity(
    installed_root: Path,
    repo_root: Path,
    label: str,
    files: tuple[str, ...] = ("plugin.yaml", "board_state.py", "bus.py", "tools.py", "__init__.py", "dashboard/plugin_api.py"),
    min_checked: int = 4,
) -> None:
    """Independent repo->install byte parity for a handful of load-bearing files."""
    checked = 0
    for rel in files:
        src = repo_root / rel
        assert src.is_file(), f"{label}: repo source {rel} is missing (test fixture drift)"
        inst = installed_root / rel
        assert inst.is_file(), f"{label}: {rel} missing from the install"
        assert _sha256(inst) == _sha256(src), f"{label}: {rel} differs from the repo"
        checked += 1
    assert checked >= min_checked, f"{label}: parity check matched too few files ({checked})"


# --------------------------------------------------------------------------- 1. fresh install


def test_fresh_install_is_complete_verifiable_and_free_of_dev_files(tmp_path):
    home = _home(tmp_path, "fresh")

    proc = _install_verify(home)
    assert proc.returncode == 0, f"install --verify failed:\n{proc.stdout}\n{proc.stderr}"
    assert "verify: OK" in proc.stdout
    assert "PARTIAL_LOCKED" not in proc.stdout

    plugin_dst = home / "plugins" / ID
    desktop_dst = home / "desktop-plugins" / ID

    for target in (plugin_dst, desktop_dst):
        assert target.is_dir(), f"missing install target {target}"
        data = _manifest(target)
        assert data["schema_version"] == 1
        assert data["version"] == _repo_version()
        assert data["installed_at_utc"].endswith("Z")
        assert "partial_locked" not in data
        assert data["files"], f"empty file map in {target}"
        for rel, expected in data["files"].items():
            fpath = target / Path(*rel.split("/"))
            assert fpath.is_file(), f"manifest lists a missing file: {fpath}"
            assert _sha256(fpath) == expected, f"manifest hash drift on {fpath}"
    assert (plugin_dst / "skills" / "swarm" / "SKILL.md").is_file()
    assert (plugin_dst / "skills" / "swarm-cooperation" / "SKILL.md").is_file()
    assert not (home / "skills" / "swarm").exists()
    assert not (home / "skills" / "swarm-cooperation").exists()

    _wait_for_quiet_repo()
    _assert_repo_parity(plugin_dst, PLUGIN_SRC, "plugin")
    _assert_repo_parity(
        desktop_dst,
        DESKTOP_SRC,
        "desktop",
        files=("plugin.js", ".hermes-package.json"),
        min_checked=2,
    )

    # Dev/test/build-only material must never reach an install.
    for key in ("plugin.yaml", "__init__.py", "board_state.py", "tools.py"):
        assert (plugin_dst / key).is_file()
    assert (plugin_dst / "dashboard" / "plugin_api.py").is_file()
    assert (desktop_dst / "plugin.js").is_file()
    for bad in NEVER_INSTALLED_DIRS:
        assert not (plugin_dst / bad).exists(), f"{bad} leaked into the plugin install"
    assert not (desktop_dst / "src").exists()
    assert not (desktop_dst / "build.mjs").exists()
    assert not list(plugin_dst.rglob("*.pyc"))
    assert not list(plugin_dst.rglob("*.db"))

    # Registration surface the host reads.
    manifest = yaml.safe_load((plugin_dst / "plugin.yaml").read_text(encoding="utf-8"))
    assert manifest["name"] == ID
    tools = list(manifest["provides_tools"])
    assert len(tools) == 9 and all(t.startswith("hive_") for t in tools)
    assert manifest["provides_hooks"] and manifest["provides_commands"]

    cfg = yaml.safe_load((home / "config.yaml").read_text(encoding="utf-8"))
    assert ID in cfg["plugins"]["enabled"]
    assert cfg["plugins"]["entries"][ID]["allow_gateway_injection"] is True

    _assert_clean(home)


# --------------------------------------------------------------------------- 2. reinstall idempotency


def test_reinstall_is_idempotent_across_trees_and_config(tmp_path):
    home = _home(tmp_path, "reinstall")
    assert _install(home).returncode == 0

    plugin_dst = home / "plugins" / ID
    desktop_dst = home / "desktop-plugins" / ID
    targets = (plugin_dst, desktop_dst)

    before = {str(t.relative_to(home)): _tree_hashes(t) for t in targets}
    manifests_before = {str(t.relative_to(home)): _manifest(t)["files"] for t in targets}
    cfg_before = (home / "config.yaml").read_text(encoding="utf-8")

    proc = _install(home)
    assert proc.returncode == 0, f"reinstall failed:\n{proc.stdout}\n{proc.stderr}"
    assert "already in the requested state" in proc.stdout

    for target in targets:
        key = str(target.relative_to(home))
        after = _tree_hashes(target)
        after.pop(MANIFEST)
        prior = {k: v for k, v in before[key].items() if k != MANIFEST}
        assert after == prior, f"reinstall changed content under {target}"
        # The receipt may only change its timestamp; the file map must be stable.
        assert _manifest(target)["files"] == manifests_before[key]

    assert (home / "config.yaml").read_text(encoding="utf-8") == cfg_before, "config.yaml drifted on reinstall"
    assert _manifest(plugin_dst).get("partial_locked") is None
    assert _install_verify(home).returncode == 0
    _assert_clean(home)


# --------------------------------------------------------------------------- 3. upgrade with stale files


def test_upgrade_replaces_changed_files_and_prunes_stale_ones(tmp_path):
    home = _home(tmp_path, "upgrade")
    assert _install(home).returncode == 0

    plugin_dst = home / "plugins" / ID
    desktop_dst = home / "desktop-plugins" / ID

    # Simulate the leftovers of an older install plus a locally patched module.
    stale_files = {
        "legacy_removed_module.py": "# dropped in an earlier wave\n",
        "tests/test_removed.py": "def test_old():\n    assert False\n",
        "__pycache__/legacy.cpython-311.pyc": "bytecode",
        ".pytest_cache/README.md": "cache",
    }
    for rel, body in stale_files.items():
        path = plugin_dst / Path(*rel.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    (desktop_dst / "legacy_panel.js").write_text("// stale panel\n", encoding="utf-8")

    patched = plugin_dst / "board_state.py"
    patched.write_text(patched.read_text(encoding="utf-8") + "\n# locally patched copy\n", encoding="utf-8")

    # A stale install must be reported by --verify before the upgrade.
    proc_bad = _install(home, "--verify")
    assert proc_bad.returncode == 1
    assert "unexpected stale file" in proc_bad.stdout or "SHA-256 mismatch" in proc_bad.stdout

    proc_up = _install(home)
    assert proc_up.returncode == 0, f"upgrade failed:\n{proc_up.stdout}\n{proc_up.stderr}"

    for rel in stale_files:
        assert not (plugin_dst / Path(*rel.split("/"))).exists(), f"stale file survived upgrade: {rel}"
    assert not (desktop_dst / "legacy_panel.js").exists()
    _wait_for_quiet_repo()
    assert _sha256(patched) == _sha256(PLUGIN_SRC / "board_state.py"), "patched module was not replaced"

    data = _manifest(plugin_dst)
    assert "partial_locked" not in data
    for rel in stale_files:
        assert rel not in data["files"]

    proc_ok = _install_verify(home)
    assert proc_ok.returncode == 0, f"upgraded install does not verify:\n{proc_ok.stdout}\n{proc_ok.stderr}"
    _assert_clean(home)


# --------------------------------------------------------------------------- 4. uninstall


def test_uninstall_removes_every_half_and_only_disables_our_plugin(tmp_path):
    home = _home(tmp_path, "uninstall")
    home.mkdir(parents=True, exist_ok=True)
    user_cfg = (
        "# hand-written config, comments must survive\n"
        "plugins:\n"
        "  enabled:\n"
        "    - keep-me\n"
        "  disabled: []\n"
        "\n"
        "gateway:\n"
        "  port: 8080\n"
    )
    (home / "config.yaml").write_text(user_cfg, encoding="utf-8")

    assert _install_verify(home).returncode == 0
    installed = [home / "plugins" / ID, home / "desktop-plugins" / ID]
    for path in installed:
        assert path.is_dir()
    assert not (home / "skills" / "swarm").exists()
    assert not (home / "skills" / "swarm-cooperation").exists()

    # A read-only file must not block removal.
    for ro in (home / "plugins" / ID / "dashboard" / "plugin_api.py", home / "desktop-plugins" / ID / "plugin.js"):
        os.chmod(ro, stat.S_IREAD)

    proc = _uninstall(home)
    assert proc.returncode == 0, f"uninstall failed:\n{proc.stdout}\n{proc.stderr}"
    for path in installed:
        assert not path.exists(), f"uninstall left {path} behind"

    text = (home / "config.yaml").read_text(encoding="utf-8")
    cfg = yaml.safe_load(text)
    assert "# hand-written config, comments must survive" in text
    assert "keep-me" in cfg["plugins"]["enabled"]
    assert ID not in (cfg["plugins"]["enabled"] or [])
    assert ID in (cfg["plugins"]["disabled"] or [])
    assert cfg["gateway"]["port"] == 8080
    assert (home / "config.yaml.bak-hermes-swarm").is_file()

    # Second uninstall is a clean no-op.
    proc_again = _uninstall(home)
    assert proc_again.returncode == 0, proc_again.stderr
    assert "not present" in proc_again.stdout
    _assert_clean(home)


def test_dry_run_and_verify_only_do_not_create_an_install(tmp_path):
    home = _home(tmp_path, "dry")
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.yaml").write_text("plugins:\n  enabled: []\n", encoding="utf-8")

    proc = _install(home, "--dry-run")
    assert proc.returncode == 0, proc.stderr
    assert not (home / "plugins").exists()
    assert not (home / "desktop-plugins").exists()
    assert (home / "config.yaml").read_text(encoding="utf-8") == "plugins:\n  enabled: []\n"

    # --verify against an empty home installs first (documented contract) ...
    assert _install_verify(home).returncode == 0
    # ... and a second --verify is read-only.
    _wait_for_quiet_repo()
    before = _tree_hashes(home / "plugins" / ID)
    assert _verify_only(home).returncode == 0
    after = {k: v for k, v in _tree_hashes(home / "plugins" / ID).items() if k != MANIFEST}
    assert after == {k: v for k, v in before.items() if k != MANIFEST}


# --------------------------------------------------------------------------- 5. path shapes


def test_install_under_path_with_spaces_and_non_ascii(tmp_path):
    home = _home(tmp_path / "parens and spaces", "Hermes Höme – ünïcode 日本語")

    proc = _install_verify(home)
    assert proc.returncode == 0, f"unicode/space path install failed:\n{proc.stdout}\n{proc.stderr}"
    assert "verify: OK" in proc.stdout
    assert (home / "plugins" / ID / "plugin.yaml").is_file()
    assert (home / "desktop-plugins" / ID / "plugin.js").is_file()
    _wait_for_quiet_repo()
    _assert_repo_parity(home / "plugins" / ID, PLUGIN_SRC, "plugin(unicode)")

    assert _install(home).returncode == 0
    assert _verify_only(home).returncode == 0

    proc_un = _uninstall(home)
    assert proc_un.returncode == 0, f"unicode/space path uninstall failed:\n{proc_un.stdout}\n{proc_un.stderr}"
    assert not (home / "plugins" / ID).exists()
    _assert_clean(home)


def _deep_home(base: Path, suffix_len: int) -> tuple[Path, int, int]:
    """Build a padded home so the deepest installed file approaches the OS limit."""
    if os.name == "nt":
        target_total, hard_cap = 250, 250  # stay under legacy MAX_PATH
    else:
        target_total, hard_cap = 320, 1024
    budget = target_total - len(str(base)) - suffix_len - 1
    parts: list[str] = []
    while budget > 45:
        parts.append("deep-segment-" + ("x" * 27))
        budget -= 41
    deep = base.joinpath(*parts) if parts else base
    return deep, len(str(deep)) + suffix_len + 1, hard_cap


def test_install_under_long_path_shape(tmp_path):
    # Longest installed relative path, so the padded root is measured against reality.
    longest = max(
        (len(p.relative_to(PLUGIN_SRC).as_posix()) for p in PLUGIN_SRC.rglob("*") if p.is_file()),
        default=48,
    )
    suffix_len = len(f"plugins/{ID}/") + longest
    base = _home(tmp_path, "longpath")
    home, deepest_len, hard_cap = _deep_home(base, suffix_len)
    if os.name == "nt" and deepest_len > hard_cap:
        pytest.skip(f"temp root too deep for a >260-char probe ({deepest_len} chars)")
    if os.name != "nt":
        assert deepest_len >= 260, f"probe did not exceed the Windows MAX_PATH boundary ({deepest_len})"

    proc = _install_verify(home)
    assert proc.returncode == 0, f"long-path install failed at {deepest_len} chars:\n{proc.stdout}\n{proc.stderr}"
    assert (home / "plugins" / ID / "plugin.yaml").is_file()
    _wait_for_quiet_repo()
    assert _sha256(home / "plugins" / ID / "board_state.py") == _sha256(PLUGIN_SRC / "board_state.py")

    proc_un = _uninstall(home)
    assert proc_un.returncode == 0, f"long-path uninstall failed:\n{proc_un.stdout}\n{proc_un.stderr}"
    assert not (home / "plugins" / ID).exists()


# --------------------------------------------------------------------------- 6. REAL Windows lock (upgrade)


needs_windows = pytest.mark.skipif(
    os.name != "nt",
    reason="Real share-mode locks need Windows: POSIX rename/unlink ignore open handles "
    "(covered by test_posix_open_handle_does_not_block_upgrade).",
)


@needs_windows
def test_real_windows_locked_file_upgrade_exits_3_keeps_siblings_then_succeeds(tmp_path):
    home = _home(tmp_path, "real-lock")
    assert _install(home).returncode == 0

    plugin_dst = home / "plugins" / ID
    locked = plugin_dst / "board_state.py"
    assert locked.is_file()

    before = _tree_hashes(plugin_dst)
    locked_sha = before["board_state.py"]
    sibling_before = {rel: sha for rel, sha in before.items() if rel != MANIFEST}
    assert len(sibling_before) > 100, "expected a full plugin tree before the locked upgrade"
    # The receipt is the authority for what was installed; the repo may still be edited
    # by another process, so content parity with the live tree is asserted after a quiet
    # window only (see test_fresh_install_* for the direct repo comparison).
    assert _manifest(plugin_dst)["files"]["board_state.py"] == locked_sha

    handle = open(locked, "rb")  # real handle: no FILE_SHARE_DELETE -> WinError 5/32
    try:
        assert len(handle.read(16)) == 16, "the lock handle is not readable"
        proc = _install(home)
        output = proc.stdout + proc.stderr

        assert proc.returncode == EXIT_PARTIAL_LOCKED, (
            f"expected exit {EXIT_PARTIAL_LOCKED} while a handle is open, got {proc.returncode}\n"
            f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
        )
        assert "PARTIAL_LOCKED" in output
        assert "board_state.py" in proc.stderr, f"locked file not named in stderr:\n{proc.stderr}"

        after = _tree_hashes(plugin_dst)

        # (a) every sibling is byte-identical — nothing was pre-deleted or half-written.
        for rel, sha in sibling_before.items():
            assert rel in after, f"sibling deleted during a locked upgrade: {rel}"
            assert after[rel] == sha, f"sibling mutated during a locked upgrade: {rel}"
        assert set(after) - set(before) == set(), f"new files appeared: {sorted(set(after) - set(before))}"

        # (b) the locked file keeps its bytes; only the receipt moves.
        assert _sha256(locked) == locked_sha
        assert after[MANIFEST] != before[MANIFEST], "receipt was not updated on a partial install"

        # (c) no temp artifacts survived the fallback.
        assert not list(plugin_dst.rglob(f"*.new-{os.getpid()}"))
        assert not list(plugin_dst.rglob("*.new-*"))
        _assert_clean(home)

        # (d) the receipt records the partial state and --verify refuses to pass.
        receipt = _manifest(plugin_dst)
        assert receipt.get("partial_locked") == ["board_state.py"]
        proc_ver = _install(home, "--verify")
        assert proc_ver.returncode == 1, f"--verify must fail on a partial install:\n{proc_ver.stdout}"
        assert "incomplete install" in proc_ver.stdout
        assert "board_state.py" in proc_ver.stdout
    finally:
        handle.close()

    # Close the handle: the same command must now converge to a clean install.
    proc_retry = _install(home)
    assert proc_retry.returncode == 0, f"retry after unlock failed:\n{proc_retry.stdout}\n{proc_retry.stderr}"

    receipt_after = _manifest(plugin_dst)
    assert "partial_locked" not in receipt_after
    assert receipt_after["files"]["board_state.py"] == _sha256(locked)

    proc_ok = _install_verify(home)
    assert proc_ok.returncode == 0, f"install does not verify after unlock:\n{proc_ok.stdout}\n{proc_ok.stderr}"
    _assert_clean(home)


@needs_windows
def test_real_windows_locked_file_uninstall_exits_3_then_completes(tmp_path):
    home = _home(tmp_path, "real-lock-uninstall")
    assert _install(home).returncode == 0

    plugin_dst = home / "plugins" / ID
    locked = plugin_dst / "board_state.py"
    desktop_dst = home / "desktop-plugins" / ID
    locked_sha = _sha256(locked)
    tree_before = _tree_hashes(home / "plugins")

    handle = open(locked, "rb")
    try:
        proc = _uninstall(home)
        assert proc.returncode == EXIT_PARTIAL_LOCKED, (
            f"expected exit {EXIT_PARTIAL_LOCKED}, got {proc.returncode}\n"
            f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
        )
        assert "locked" in (proc.stdout + proc.stderr).lower()
        assert "board_state.py" in (proc.stdout + proc.stderr)
        # OPS-07: a held file refuses the whole removal — no half-removed tree, and the
        # plugin is still enabled because its files are still installed.
        assert _sha256(locked) == locked_sha
        assert _tree_hashes(home / "plugins") == tree_before, "a refused uninstall removed files"
        assert desktop_dst.exists()
        assert (plugin_dst / "skills" / "swarm" / "SKILL.md").is_file()
        cfg = yaml.safe_load((home / "config.yaml").read_text(encoding="utf-8"))
        assert ID in (cfg["plugins"].get("enabled") or []), "uninstall disabled a still-present install"
        assert not (home / ".hermes-swarm-quarantine").exists()
        assert not (home / ".hermes-swarm-uninstall.json").exists()
    finally:
        handle.close()

    proc_retry = _uninstall(home)
    assert proc_retry.returncode == 0, f"uninstall retry failed:\n{proc_retry.stdout}\n{proc_retry.stderr}"
    assert not plugin_dst.exists()
    _assert_clean(home)


# --------------------------------------------------------------------------- 7. control case


@pytest.mark.skipif(os.name == "nt", reason="POSIX rename/unlink ignore open handles by design")
def test_posix_open_handle_does_not_block_upgrade(tmp_path):
    """Control: on POSIX the very same scenario must succeed, so the Windows test is real."""
    home = _home(tmp_path, "posix-handle")
    _wait_for_quiet_repo()
    assert _install(home).returncode == 0

    locked = home / "plugins" / ID / "board_state.py"
    repo_sha = _sha256(PLUGIN_SRC / "board_state.py")
    handle = open(locked, "rb")
    try:
        proc = _install(home)
        assert proc.returncode == 0, f"POSIX install blocked by an open handle:\n{proc.stdout}\n{proc.stderr}"
    finally:
        handle.close()

    assert _sha256(locked) == repo_sha
    assert _verify_only(home).returncode == 0


# --------------------------------------------------------------------------- 8. BOM merge (OS-04)

BOM = b"\xef\xbb\xbf"
BOM_CONFIG = (
    "# hand-written config: comments and order must survive\r\n"
    "model: gpt-5 # keep this\r\n"
    "plugins:\r\n"
    "  enabled:\r\n"
    "    - other-plugin\r\n"
    "  disabled: []\r\n"
    "\r\n"
    "gateway:\r\n"
    "  port: 8080\r\n"
)


def _load_install_module(name: str):
    spec = importlib.util.spec_from_file_location(name, INSTALL)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _plugins_blocks(raw: bytes) -> int:
    """Count top-level ``plugins:`` mapping lines in a config's bytes."""
    text = raw.decode("utf-8-sig")
    return sum(1 for line in text.splitlines() if re.match(r"^plugins:\s*(?:\{\s*\})?\s*(?:#.*)?$", line))


def _bare_lf(raw: bytes) -> int:
    """LF bytes not preceded by CR — proof no LF leaked into a CRLF file."""
    return raw.count(b"\n") - raw.count(b"\r\n")


def _freeze_repo(inst, tmp_path: Path) -> None:
    """Point the installer at a stable snapshot of the repo source trees.

    Other tests in this suite tolerate live repo edits by retrying; this test
    must also assert a clean ``--verify``, which compares the install against
    the source tree. A snapshot makes that comparison deterministic while other
    agents/worktrees may be editing the checkout.
    """
    snap = tmp_path / "repo-snapshot"
    plugin = snap / "plugin"
    desktop = snap / "desktop"
    shutil.copytree(PLUGIN_SRC, plugin, ignore=inst.IGNORE)
    shutil.copytree(DESKTOP_SRC, desktop, ignore=inst.IGNORE)
    inst.PLUGIN_SRC = plugin
    inst.DESKTOP_SRC = desktop
    inst.SKILLS_SRC = plugin / "skills"


def test_bom_config_merges_into_one_plugins_block_and_preserves_other_plugins(tmp_path, capsys):
    """OS-04: a UTF-8 BOM must not hide the existing ``plugins:`` block.

    Previously the BOM defeated the first-line match, install appended a second
    block, and yaml last-wins silently dropped ``other-plugin`` while reporting
    success. Now install must keep exactly one block, the other plugin, the BOM
    and the file's CRLF endings — and be idempotent on reinstall.
    """
    inst = _load_install_module("install_v25_bom_install")
    _freeze_repo(inst, tmp_path)
    home = _home(tmp_path, "bom")
    home.mkdir(parents=True)
    cfg = home / "config.yaml"
    original = BOM + BOM_CONFIG.encode("utf-8")
    cfg.write_bytes(original)

    rc = inst.main(["--hermes-home", str(home)])
    first = capsys.readouterr()
    assert rc == 0, f"BOM install failed:\n{first.out}\n{first.err}"

    raw = cfg.read_bytes()
    assert raw.startswith(BOM), "the file's UTF-8 BOM was dropped"
    assert BOM not in raw[len(BOM) :], "a second BOM was written"
    assert _plugins_blocks(raw) == 1, (
        f"installer wrote {_plugins_blocks(raw)} top-level plugins blocks:\n{raw.decode('utf-8-sig')}"
    )
    assert _bare_lf(raw) == 0, "installer mixed bare LF into a CRLF config"

    text = raw.decode("utf-8-sig")
    parsed = yaml.safe_load(text)
    assert parsed["plugins"]["enabled"] == ["other-plugin", ID]
    assert parsed["plugins"]["entries"][ID]["allow_gateway_injection"] is True
    assert parsed["gateway"]["port"] == 8080
    assert "# hand-written config: comments and order must survive" in text
    assert "# keep this" in text

    backup = home / "config.yaml.bak-hermes-swarm"
    assert backup.is_file(), "no backup was taken before editing the config"
    assert backup.read_bytes() == original, "the backup is not byte-identical to the original"

    assert inst.verify_install(home) == 0, "BOM install does not verify"

    # Idempotent reinstall: no second block, no config drift, no rewrite.
    rc_again = inst.main(["--hermes-home", str(home)])
    second = capsys.readouterr()
    assert rc_again == 0, f"reinstall failed:\n{second.out}\n{second.err}"
    assert "already in the requested state" in second.out
    assert cfg.read_bytes() == raw, "config drifted on an idempotent reinstall"


def test_bom_config_uninstall_disables_us_without_dropping_other_plugins(tmp_path):
    """The BOM fix applies to the disable path too (uninstall must not no-op)."""
    home = _home(tmp_path, "bom-uninstall")
    home.mkdir(parents=True)
    cfg = home / "config.yaml"
    cfg.write_bytes(BOM + BOM_CONFIG.encode("utf-8"))

    assert _install(home).returncode == 0
    proc = _uninstall(home)
    assert proc.returncode == 0, f"BOM uninstall failed:\n{proc.stdout}\n{proc.stderr}"

    raw = cfg.read_bytes()
    assert raw.startswith(BOM), "uninstall dropped the BOM"
    assert _plugins_blocks(raw) == 1
    assert _bare_lf(raw) == 0
    parsed = yaml.safe_load(raw.decode("utf-8-sig"))
    assert parsed["plugins"]["enabled"] == ["other-plugin"]
    assert ID in (parsed["plugins"]["disabled"] or [])
    assert parsed["gateway"]["port"] == 8080


def test_duplicate_top_level_plugins_blocks_are_refused_not_written(tmp_path):
    """Defense in depth: never write a config that already holds two blocks."""
    inst = _load_install_module("install_v25_duplicate_guard")
    home = _home(tmp_path, "duplicate")
    home.mkdir(parents=True)
    cfg = home / "config.yaml"
    original = "plugins:\n  enabled: []\nplugins:\n  enabled: []\n"
    cfg.write_text(original, encoding="utf-8")

    with pytest.raises(SystemExit) as excinfo:
        inst.patch_config(home, enable=True, dry=False)

    failure = excinfo.value
    assert failure.code == 1
    assert getattr(failure, "error_code", "") == "DUPLICATE_YAML_KEY"
    assert "duplicate top-level key(s): plugins" in failure.message
    assert cfg.read_text(encoding="utf-8") == original, "a refused write still modified the config"
    assert not (home / "config.yaml.bak-hermes-swarm").exists()


def test_bom_lf_config_matches_the_reported_repro(tmp_path):
    """The exact OS-04 repro: BOM + LF + a second enabled plugin."""
    inst = _load_install_module("install_v25_bom_lf")
    home = _home(tmp_path, "bom-lf")
    home.mkdir(parents=True)
    cfg = home / "config.yaml"
    cfg.write_bytes(BOM + b"plugins:\n  enabled:\n    - other-plugin\n")

    inst.patch_config(home, enable=True, dry=False)

    raw = cfg.read_bytes()
    assert raw.startswith(BOM)
    assert _plugins_blocks(raw) == 1, raw.decode("utf-8-sig")
    assert _bare_lf(raw) == raw.count(b"\n"), "an LF config was rewritten with CRLF"
    parsed = yaml.safe_load(raw.decode("utf-8-sig"))
    assert parsed["plugins"]["enabled"] == ["other-plugin", ID]

    # The public helper is BOM-tolerant on its own, not only through patch_config.
    out = inst.enable_plugin("\ufeffplugins:\n  enabled:\n    - a\n")
    assert out.count("plugins:") == 1
    assert yaml.safe_load(out)["plugins"]["enabled"] == ["a", ID]


# --------------------------------------------------------------------------- 9. read-only home (OS-03)

_IS_ROOT = bool(hasattr(os, "geteuid") and os.geteuid() == 0)


@pytest.mark.skipif(os.name == "nt", reason="Windows ignores directory mode bits when creating entries")
@pytest.mark.skipif(_IS_ROOT, reason="root bypasses POSIX mode bits")
def test_readonly_home_fails_typed_before_copying_anything(tmp_path):
    home_parent = _home(tmp_path, "readonly-parent")
    home_parent.mkdir(parents=True)
    home = home_parent / "home"
    os.chmod(home_parent, 0o555)
    try:
        proc = _install(home)
    finally:
        os.chmod(home_parent, 0o755)

    output = proc.stdout + proc.stderr
    assert proc.returncode == 1, f"expected rc 1 for a read-only home, got {proc.returncode}\n{output}"
    assert "install: FAILED [HOME_NOT_WRITABLE]" in proc.stderr
    assert str(home_parent) in proc.stderr
    assert "fix:" in proc.stderr
    assert "Traceback (most recent call last)" not in output, output
    assert not home.exists(), "a read-only home must not be partially created"


@pytest.mark.skipif(os.name != "nt", reason="chmod maps to FILE_ATTRIBUTE_READONLY on Windows")
def test_windows_readonly_config_fails_typed_before_copying(tmp_path):
    home = _home(tmp_path, "readonly-config")
    home.mkdir(parents=True)
    cfg = home / "config.yaml"
    original = "plugins:\n  enabled: []\n"
    cfg.write_text(original, encoding="utf-8")
    os.chmod(cfg, stat.S_IREAD)
    try:
        proc = _install(home)
    finally:
        os.chmod(cfg, stat.S_IWRITE | stat.S_IREAD)

    output = proc.stdout + proc.stderr
    assert proc.returncode == 1, f"expected rc 1 for a read-only config, got {proc.returncode}\n{output}"
    assert "install: FAILED [CONFIG_READ_ONLY]" in proc.stderr
    assert "Traceback (most recent call last)" not in output, output
    assert cfg.read_text(encoding="utf-8") == original
    assert not (home / "plugins").exists(), "preflight must run before any tree copy"


def test_permission_error_during_copy_is_a_typed_error_not_a_traceback(tmp_path, monkeypatch, capsys):
    """Any permission error mid-copy must surface as the envelope, never a traceback."""
    inst = _load_install_module("install_v25_copy_permission")
    home = _home(tmp_path, "copy-permission")
    real_copytree = inst.shutil.copytree

    def _deny_plugin_tree(src, dst, *args, **kwargs):
        if Path(src).resolve() == PLUGIN_SRC.resolve():
            raise PermissionError(13, "Permission denied", str(dst))
        return real_copytree(src, dst, *args, **kwargs)

    monkeypatch.setattr(inst.shutil, "copytree", _deny_plugin_tree)
    rc = inst.main(["--hermes-home", str(home)])
    captured = capsys.readouterr()
    output = captured.out + captured.err

    assert rc == inst.EXIT_ERROR == 1
    assert "install: FAILED [HOME_NOT_WRITABLE]" in captured.err
    assert "PermissionError" in captured.err and "EACCES" in captured.err
    assert "fix:" in captured.err
    assert "Traceback (most recent call last)" not in output, output
    staging_root = home / "plugins"
    if staging_root.is_dir():
        assert not list(staging_root.glob(".*.staging-*")), "staging dir survived a failed copy"


# --------------------------------------------------------------------------- 10. INS-03 lossless config rewrite

INS03_CONFIG = (
    "# hand-written config: comments must survive\r\n"
    "model: gpt-5 # keep this\r\n"
    "plugins:\r\n"
    "  enabled: [other-plugin, hermes-swarm]  # order matters\r\n"
    "  disabled: []  # nothing disabled yet\r\n"
    "\r\n"
    "gateway:\r\n"
    "  port: 8080\r\n"
)


def test_install_preserves_flow_list_inline_comment_and_empty_list_type(tmp_path):
    """INS-03: expanding ``enabled: [..]`` must keep its inline comment, and ``[]``.

    The audit repro: a flow list came back as a block list with ``# order matters``
    deleted, and ``disabled: []`` came back as a bare key that ``yaml.safe_load``
    reads as ``None``. Neither may happen, and a second install must not drift.
    """
    home = _home(tmp_path, "ins03")
    home.mkdir(parents=True)
    cfg = home / "config.yaml"
    cfg.write_bytes(INS03_CONFIG.encode("utf-8"))

    proc = _install(home)
    assert proc.returncode == 0, f"install failed:\n{proc.stdout}\n{proc.stderr}"

    raw = cfg.read_bytes()
    text = raw.decode("utf-8")
    parsed = yaml.safe_load(text)

    assert parsed["plugins"]["enabled"] == ["other-plugin", ID]
    assert parsed["plugins"]["disabled"] == [], "an empty list was rewritten into a null"
    assert isinstance(parsed["plugins"]["disabled"], list)
    assert parsed["gateway"]["port"] == 8080
    for comment in ("# hand-written config: comments must survive", "# keep this", "# order matters", "# nothing disabled yet"):
        assert comment in text, f"installer deleted {comment!r}:\n{text}"
    enabled_line = next(line for line in text.splitlines() if line.strip().startswith("enabled:"))
    assert "# order matters" in enabled_line, f"the inline comment left the enabled key: {enabled_line!r}"
    assert _bare_lf(raw) == 0, "installer mixed bare LF into a CRLF config"

    # Idempotent: the second install must not re-flow the lists or lose anything.
    proc_again = _install(home)
    assert proc_again.returncode == 0, f"reinstall failed:\n{proc_again.stdout}\n{proc_again.stderr}"
    assert cfg.read_bytes() == raw, "config drifted on an idempotent reinstall"


def test_disabling_the_only_plugin_keeps_enabled_an_empty_list(tmp_path):
    """An emptied ``plugins.enabled`` must stay ``[]`` — never become a null key."""
    home = _home(tmp_path, "ins03-disabled")
    home.mkdir(parents=True)
    cfg = home / "config.yaml"
    cfg.write_bytes(
        b"# solo install\r\nplugins:\r\n  enabled:\r\n    - hermes-swarm\r\n  disabled: []\r\n"
    )

    assert _install(home).returncode == 0
    proc = _uninstall(home)
    assert proc.returncode == 0, f"uninstall failed:\n{proc.stdout}\n{proc.stderr}"

    text = cfg.read_text(encoding="utf-8")
    parsed = yaml.safe_load(text)
    assert isinstance(parsed["plugins"]["enabled"], list), text
    assert parsed["plugins"]["enabled"] == [], text
    assert parsed["plugins"]["disabled"] == [ID], text
    assert "# solo install" in text


def test_config_rewrite_helpers_are_lossless_on_their_own(tmp_path):
    """Unit-level proof of the same contract, without a full install."""
    inst = _load_install_module("install_v25_ins03_helpers")

    on = inst.enable_plugin('plugins:\n  enabled: ["a,b", c]  # keep\n  disabled: []\n')
    parsed = yaml.safe_load(on)
    assert parsed["plugins"]["enabled"] == ["a,b", "c", ID]
    assert parsed["plugins"]["disabled"] == []
    assert "# keep" in on and "keep" in on.split("#", 1)[1]
    assert inst.enable_plugin(on) == on, "second pass rewrote the config"

    off = inst.disable_plugin(on)
    assert yaml.safe_load(off)["plugins"]["enabled"] == ["a,b", "c"]
    assert yaml.safe_load(off)["plugins"]["disabled"] == [ID]
    assert "# keep" in off

    # A config with no plugins block at all is created with real (empty) lists.
    fresh = inst.enable_plugin("model: gpt-5\n")
    assert yaml.safe_load(fresh)["plugins"]["disabled"] == []
    assert yaml.safe_load(fresh)["plugins"]["enabled"] == [ID]
