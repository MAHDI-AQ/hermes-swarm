"""INS-08 — a crashed run's `.old-<pid>` tree must never survive install, verify, or uninstall.

The audit at ``39d5c89`` proved that killing an install inside its swap window leaves
``plugins/hermes-swarm.old-<pid>`` behind: install and ``--verify`` both returned 0,
plugin discovery collected two manifests with key ``hermes-swarm``, and
``resolve_manifest_winners()`` picked the stale 22.0.0 copy — a silent downgrade that
verify reported as OK.

The contract these tests hold the installer to:

* install / ``--verify`` / ``--uninstall`` sweep ``<ID>.old-<pid>``,
  ``.<ID>.staging-<pid>`` and ``<file>.new-<pid>`` siblings; a tree whose owner pid is
  gone is quarantined and removed with a typed ``STALE_SWAP_TREE_REAPED`` warning, so
  exactly one ``hermes-swarm`` manifest resolves afterwards;
* a tree a *running* process owns is never touched — the negative control spawns a
  live pid, names its tree ``hermes-swarm.old-<that pid>``, and asserts the tree is
  byte-identical after an install that reports the conflict (exit 3) instead of
  claiming success;
* ``--verify`` refuses a duplicate key, naming both manifest paths and versions,
  rather than returning 0 next to a stale copy.

Everything runs as a subprocess against a throwaway ``--hermes-home`` under
``tmp_path``; ``HERMES_HOME`` is stripped from the child environment so the real user
home is never read or written.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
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

ID = "hermes-swarm"
STALE_PID = 999999
TIMEOUT = 600


# --------------------------------------------------------------------------- helpers


def _child_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k != "HERMES_HOME"}
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["HERMES_DISABLE_LAZY_INSTALLS"] = "1"
    return env


def _run(*args: str, timeout: int = TIMEOUT) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(INSTALL), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=_child_env(),
        cwd=str(REPO_ROOT),
        timeout=timeout,
        check=False,
    )


def _run_script(script: Path, *args: str, timeout: int = TIMEOUT) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(script), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=_child_env(),
        cwd=str(REPO_ROOT),
        timeout=timeout,
        check=False,
    )


def _install(home: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    return _run(*extra, "--hermes-home", str(home))


def _uninstall_script(home: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    return _run_script(UNINSTALL, *extra, "--hermes-home", str(home))


def _verify(home: Path) -> subprocess.CompletedProcess[str]:
    return _install(home, "--verify")


def _home(tmp_path: Path, name: str = "home") -> Path:
    home = tmp_path / name
    resolved_home = home.resolve()
    resolved_tmp = tmp_path.resolve()
    assert resolved_tmp in resolved_home.parents, f"refusing to operate outside tmp_path: {resolved_home}"
    return home


def _combined(proc: subprocess.CompletedProcess[str]) -> str:
    return f"{proc.stdout}\n{proc.stderr}"


def _stamp_version(tree: Path, version: str) -> None:
    """Rewrite ``plugin.yaml``'s version so a stale copy is distinguishable."""
    manifest = tree / "plugin.yaml"
    text = manifest.read_text(encoding="utf-8")
    updated = re.sub(r'(?m)^version:\s*".*"$', f'version: "{version}"', text, count=1)
    assert updated != text, f"could not stamp {manifest}"
    manifest.write_text(updated, encoding="utf-8")


def _seed_old_tree(home: Path, pid: int, version: str = "22.0.0") -> Path:
    """The exact artifact a run killed inside its rename window leaves behind."""
    live = home / "plugins" / ID
    assert live.is_dir(), "seed_old_tree needs an installed plugin tree"
    stale = home / "plugins" / f"{ID}.old-{pid}"
    if stale.exists():
        shutil.rmtree(stale)
    shutil.copytree(live, stale)
    _stamp_version(stale, version)
    return stale


def _seed_staging_tree(home: Path, pid: int, version: str = "23.0.0") -> Path:
    staging = home / "plugins" / f".{ID}.staging-{pid}"
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    (staging / "plugin.yaml").write_text(f'name: {ID}\nversion: "{version}"\n', encoding="utf-8")
    return staging


def _manifests_for_key(home: Path, key: str = ID) -> list[tuple[str, str]]:
    """Independent discovery-style scan: ``(directory name, version)`` per matching manifest."""
    out: list[tuple[str, str]] = []
    for manifest in sorted((home / "plugins").glob("*/plugin.yaml")):
        data = yaml.safe_load(manifest.read_text(encoding="utf-8-sig")) or {}
        if isinstance(data, dict) and str(data.get("name") or "").strip() == key:
            out.append((manifest.parent.name, str(data.get("version") or "").strip()))
    return out


def _leftovers(home: Path) -> list[str]:
    """``.old-<pid>`` / ``.staging-<pid>`` / ``.new-<pid>`` artifacts anywhere in the homes."""
    found: list[str] = []
    for sub in ("plugins", "desktop-plugins", "skills"):
        base = home / sub
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if re.search(r"\.(?:old|staging|new)-\d+$", path.name):
                found.append(path.relative_to(home).as_posix())
    return found


def _load_install_module(name: str):
    spec = importlib.util.spec_from_file_location(name, INSTALL)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def installed_home(tmp_path: Path) -> Path:
    home = _home(tmp_path, "ins08")
    proc = _install(home)
    assert proc.returncode == 0, f"baseline install failed:\n{_combined(proc)}"
    assert _leftovers(home) == []
    return home


# --------------------------------------------------------------- 1. install reaps


def test_install_reaps_crashed_run_leftovers_and_verify_stays_green(installed_home: Path):
    """``.old-999999`` + ``.staging-999999`` + inline ``.new-999999`` all go, one manifest left."""
    home = installed_home
    stale = _seed_old_tree(home, STALE_PID)
    staging = _seed_staging_tree(home, STALE_PID)
    inline = home / "plugins" / ID / "board_state.py.new-999999"
    inline.write_text("# temp file from a killed in-place install\n", encoding="utf-8")

    # The repro state: two manifests with key hermes-swarm, the stale one winning.
    before = dict(_manifests_for_key(home))
    assert before[stale.name] == "22.0.0" and before[ID] != "22.0.0", before
    assert len(before) >= 2

    proc = _install(home)
    output = _combined(proc)

    assert proc.returncode == 0, output
    assert "STALE_SWAP_TREE_REAPED" in proc.stderr, output
    assert f"owner pid {STALE_PID}" in proc.stderr
    assert not stale.exists() and not staging.exists() and not inline.exists(), _leftovers(home)
    assert _leftovers(home) == [], _leftovers(home)

    remaining = _manifests_for_key(home)
    assert [name for name, _ver in remaining] == [ID], remaining
    assert not (home / ".hermes-swarm-quarantine").exists(), "quarantine residue survived a clean reap"

    verify = _verify(home)
    assert verify.returncode == 0, _combined(verify)
    assert "verify: OK" in verify.stdout
    assert "STALE_SWAP_TREE" not in verify.stderr


def test_install_reaps_leftovers_in_desktop_and_skill_trees(installed_home: Path):
    """The sweep is not plugin-only: desktop and skill siblings are reaped too."""
    home = installed_home
    desktop = home / "desktop-plugins" / f"{ID}.old-{STALE_PID}"
    shutil.copytree(home / "desktop-plugins" / ID, desktop)
    skill = home / "skills" / f"swarm.old-{STALE_PID}"
    shutil.copytree(home / "skills" / "swarm", skill)

    proc = _install(home)
    assert proc.returncode == 0, _combined(proc)
    assert not desktop.exists() and not skill.exists(), _leftovers(home)
    assert _leftovers(home) == []


def test_uninstall_reaps_a_stale_tree_instead_of_leaving_it_behind(installed_home: Path):
    home = installed_home
    stale = _seed_old_tree(home, STALE_PID)

    proc = _install(home, "--uninstall")
    assert proc.returncode == 0, _combined(proc)
    assert not stale.exists(), "uninstall left a stale duplicate behind"
    assert _leftovers(home) == []
    assert _manifests_for_key(home) == []


def test_uninstall_script_reaps_stale_duplicate_trees(installed_home: Path):
    """``scripts/uninstall.py`` (the real entry point) must not leave a stale winner."""
    home = installed_home
    stale = _seed_old_tree(home, STALE_PID)
    staging = _seed_staging_tree(home, STALE_PID)

    proc = _uninstall_script(home)
    output = _combined(proc)

    assert proc.returncode == 0, output
    assert "STALE_SWAP_TREE_REAPED" in proc.stderr, output
    assert "Traceback (most recent call last)" not in output
    assert not stale.exists() and not staging.exists(), _leftovers(home)
    assert _leftovers(home) == []
    assert _manifests_for_key(home) == [], "a hermes-swarm manifest survived the removal"
    assert not (home / "plugins" / ID).exists()
    cfg = yaml.safe_load((home / "config.yaml").read_text(encoding="utf-8")) or {}
    assert ID not in ((cfg.get("plugins") or {}).get("enabled") or [])


def test_uninstall_script_never_deletes_a_live_owners_tree(tmp_path: Path):
    """Negative control for the removal path: a running pid's tree stays, and it says so."""
    home = _home(tmp_path, "uninstall-live")
    assert _install(home).returncode == 0

    owner = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(180)"],
        env=_child_env(),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        assert owner.poll() is None
        stale = _seed_old_tree(home, owner.pid)
        before = {p.relative_to(stale).as_posix(): p.read_bytes() for p in stale.rglob("*") if p.is_file()}
        assert before

        proc = _uninstall_script(home)
        output = _combined(proc)

        assert proc.returncode == 0, output
        assert "STALE_SWAP_TREE_LIVE" in proc.stderr, output
        assert str(owner.pid) in proc.stderr, output
        assert stale.is_dir(), "uninstall deleted a live process's tree"
        after = {p.relative_to(stale).as_posix(): p.read_bytes() for p in stale.rglob("*") if p.is_file()}
        assert after == before, "uninstall modified a live process's tree"
        assert "note:" in proc.stderr and stale.name in proc.stderr, output
        # Everything this plugin owns is still gone, and the plugin is disabled.
        assert not (home / "plugins" / ID).exists()
        cfg = yaml.safe_load((home / "config.yaml").read_text(encoding="utf-8")) or {}
        assert ID not in ((cfg.get("plugins") or {}).get("enabled") or [])
    finally:
        owner.kill()
        owner.wait(timeout=30)

    # Once the owner exits the leftover is stale, and the next removal reaps it.
    proc = _run("--uninstall", "--hermes-home", str(home))
    assert proc.returncode == 0, _combined(proc)
    assert not stale.exists()
    assert _leftovers(home) == []
    assert _manifests_for_key(home) == []


def test_uninstall_script_dry_run_names_the_reap_and_touches_nothing(installed_home: Path):
    home = installed_home
    stale = _seed_old_tree(home, STALE_PID)
    before = (stale / "plugin.yaml").read_bytes()

    proc = _uninstall_script(home, "--dry-run")
    assert proc.returncode == 0, _combined(proc)
    assert "would reap" in proc.stdout and stale.name in proc.stdout, proc.stdout
    assert stale.is_dir() and (stale / "plugin.yaml").read_bytes() == before
    assert (home / "plugins" / ID / "plugin.yaml").is_file(), "a dry run removed the install"


def test_uninstall_script_refuses_before_touching_a_stale_tree(tmp_path: Path):
    """A live gateway pid still means exit 4 with zero mutations — the sweep runs later."""
    home = _home(tmp_path, "uninstall-refuse")
    assert _install(home).returncode == 0
    stale = _seed_old_tree(home, STALE_PID)
    before = (stale / "plugin.yaml").read_bytes()
    (home / "gateway.pid").write_text(
        json.dumps(
            {
                "pid": os.getpid(),
                "kind": "hermes-gateway",
                "argv": [sys.executable, "-m", "hermes_cli.main", "gateway", "run"],
                "hermes_home": str(home),
            }
        ),
        encoding="utf-8",
    )

    proc = _uninstall_script(home)
    assert proc.returncode == 4, _combined(proc)
    assert stale.is_dir() and (stale / "plugin.yaml").read_bytes() == before, "a refusal mutated the home"
    assert (home / "plugins" / ID / "plugin.yaml").is_file()
    assert "STALE_SWAP_TREE" not in _combined(proc)


def test_dry_run_names_the_reap_and_touches_nothing(installed_home: Path):
    home = installed_home
    stale = _seed_old_tree(home, STALE_PID)
    before = (stale / "plugin.yaml").read_bytes()

    proc = _install(home, "--dry-run")
    assert proc.returncode == 0, _combined(proc)
    assert "would reap" in proc.stdout and stale.name in proc.stdout, proc.stdout
    assert stale.is_dir() and (stale / "plugin.yaml").read_bytes() == before


def test_sweep_ignores_leftovers_that_are_not_ours(installed_home: Path):
    """A foreign plugin's ``.old-<pid>`` sibling is never deleted or reported."""
    home = installed_home
    foreign = home / "plugins" / "other-plugin.old-999999"
    foreign.mkdir()
    (foreign / "plugin.yaml").write_text('name: other-plugin\nversion: "1.0.0"\n', encoding="utf-8")

    proc = _install(home)
    assert proc.returncode == 0, _combined(proc)
    assert foreign.is_dir(), "the sweep deleted a tree that is not hermes-swarm"
    assert foreign.name not in proc.stderr
    verify = _verify(home)
    assert verify.returncode == 0, _combined(verify)


# --------------------------------------------------------------- 2. verify refuses


def test_verify_refuses_a_dead_pid_duplicate_instead_of_reporting_ok(installed_home: Path):
    """``--verify`` names both manifests (path + version) and exits 1 — never OK."""
    home = installed_home
    stale = _seed_old_tree(home, STALE_PID)
    live_manifest = home / "plugins" / ID / "plugin.yaml"
    stale_manifest = stale / "plugin.yaml"

    proc = _verify(home)
    output = _combined(proc)

    assert proc.returncode == 1, f"a stale duplicate must fail verify:\n{output}"
    assert "verify: FAILED" in proc.stdout
    assert "duplicate plugin key" in output
    assert str(live_manifest) in output and str(stale_manifest) in output, output
    assert "22.0.0" in output, output
    assert "verify: OK" not in proc.stdout
    assert "Traceback (most recent call last)" not in output

    # The run that reports the duplicate may also repair it; a confirming re-run is green.
    again = _verify(home)
    assert again.returncode == 0, _combined(again)
    assert not stale.exists()
    assert [name for name, _v in _manifests_for_key(home)] == [ID]


def test_verify_reaps_manifest_less_debris_without_failing_the_install(installed_home: Path):
    """A bare ``.staging-<pid>`` dir (no manifest) is debris: reaped, verify stays green."""
    home = installed_home
    staging = home / "plugins" / f".{ID}.staging-{STALE_PID}"
    staging.mkdir()
    (staging / "leftover.tmp").write_text("half-copied\n", encoding="utf-8")

    proc = _verify(home)
    assert "STALE_SWAP_TREE_REAPED" in proc.stderr, _combined(proc)
    assert not staging.exists()
    assert proc.returncode == 0, _combined(proc)
    again = _verify(home)
    assert again.returncode == 0, _combined(again)
    assert _leftovers(home) == []


# --------------------------------------------------------------- 3. live-pid control


def test_live_pid_tree_is_never_reaped_and_install_does_not_claim_success(tmp_path: Path):
    """Negative control: a running owner's tree stays byte-identical; install exits 3."""
    home = _home(tmp_path, "live-owner")
    assert _install(home).returncode == 0

    owner = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(180)"],
        env=_child_env(),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        # Wait until the owner is actually observable as running.
        deadline = time.monotonic() + 15
        assert owner.poll() is None
        stale = _seed_old_tree(home, owner.pid)
        before = {p.relative_to(stale).as_posix(): p.read_bytes() for p in stale.rglob("*") if p.is_file()}
        assert before

        proc = _install(home)
        output = _combined(proc)

        assert "STALE_SWAP_TREE_LIVE" in proc.stderr, output
        assert str(owner.pid) in proc.stderr, output
        assert stale.is_dir(), "a live process's tree was deleted"
        after = {p.relative_to(stale).as_posix(): p.read_bytes() for p in stale.rglob("*") if p.is_file()}
        assert after == before, "a live process's tree was modified"
        assert proc.returncode == 3, f"install must not report success beside a live duplicate:\n{output}"
        assert "STALE_SWAP_TREE" in proc.stderr
        assert len(_manifests_for_key(home)) == 2

        verify = _verify(home)
        assert verify.returncode == 1, _combined(verify)
        assert str(owner.pid) in verify.stdout and "verify: OK" not in verify.stdout
        assert stale.is_dir(), "verify deleted a live process's tree"
    finally:
        owner.kill()
        owner.wait(timeout=30)

    # Once the owner is gone the same tree is stale, and the retry converges.
    proc = _install(home)
    assert proc.returncode == 0, _combined(proc)
    assert not stale.exists()
    assert _leftovers(home) == []
    assert [name for name, _v in _manifests_for_key(home)] == [ID]
    verify = _verify(home)
    assert verify.returncode == 0, _combined(verify)


@pytest.mark.skipif(os.name != "nt", reason="image-name pid-reuse probe is a Windows behaviour")
def test_recycled_pid_does_not_hide_a_stale_tree(tmp_path: Path):
    """A live pid whose image is not Python/Hermes is a *reuse*: the tree is stale, reap it."""
    home = _home(tmp_path, "pid-reuse")
    assert _install(home).returncode == 0

    # cmd.exe/ping.exe: alive, but certainly not a Hermes/Python installer.
    other = subprocess.Popen(
        ["cmd", "/c", "ping", "-n", "60", "127.0.0.1"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        assert other.poll() is None
        stale = _seed_old_tree(home, other.pid)
        proc = _install(home)
        assert proc.returncode == 0, _combined(proc)
        assert "STALE_SWAP_TREE_REAPED" in proc.stderr, _combined(proc)
        assert not stale.exists(), "a recycled pid kept a stale duplicate alive"
        assert [name for name, _v in _manifests_for_key(home)] == [ID]
    finally:
        other.kill()
        other.wait(timeout=30)


# --------------------------------------------------------------- 4. unit-level guards


def test_leftover_matcher_targets_swap_artifacts_only():
    inst = _load_install_module("install_v25_ins08_matcher")
    pattern = inst._LEFTOVER_RE

    cases = {
        f"{ID}.old-999999": ("old", 999999),
        f".{ID}.staging-12": ("staging", 12),
        "board_state.py.new-4242": ("new", 4242),
    }
    for name, (kind, pid) in cases.items():
        match = pattern.match(name)
        assert match is not None, name
        assert match.group("kind") == kind and int(match.group("pid")) == pid

    for name in (ID, "swarm", ".hermes-swarm-quarantine", "plugins", "hermes-swarm.old", "x.old-" + "z"):
        assert pattern.match(name) is None, name

    # Only our own base names are swept, never another plugin's trees.
    assert inst._swap_target_names() >= {ID, "swarm", "swarm-cooperation"}


def test_pid_probe_and_quarantine_are_safe(tmp_path: Path):
    inst = _load_install_module("install_v25_ins08_probe")
    assert inst._pid_alive(os.getpid()) is True
    assert inst._pid_alive(0) is False
    assert inst._pid_alive(-5) is False
    assert inst._owner_alive(os.getpid()) is True, "our own python process must count as a live owner"
    assert inst._owner_alive(0) is False

    home = _home(tmp_path, "quarantine")
    home.mkdir()
    victim = home / "plugins" / f"{ID}.old-999999"
    victim.mkdir(parents=True)
    (victim / "plugin.yaml").write_text(f'name: {ID}\nversion: "22.0.0"\n', encoding="utf-8")

    assert inst._quarantine_and_remove(home, victim) == []
    assert not victim.exists()
    assert not (home / inst.QUARANTINE_DIRNAME).exists(), "quarantine root outlived a successful reap"


def test_verify_of_a_healthy_install_reports_no_leftover_noise(installed_home: Path):
    proc = _verify(installed_home)
    assert proc.returncode == 0, _combined(proc)
    assert "STALE_SWAP_TREE" not in _combined(proc)
    assert "duplicate plugin key" not in _combined(proc)
    data = json.loads((installed_home / "plugins" / ID / ".install-manifest.json").read_text(encoding="utf-8"))
    assert data["version"] and "partial_locked" not in data
    assert (installed_home / "plugins" / ID / "plugin.yaml").is_file()
    assert PLUGIN_SRC.is_dir()
