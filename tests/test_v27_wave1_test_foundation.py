"""v27 Wave 1 (SIMP-09 / report 4 ``G4``): deterministic, fast test foundation.

Three contracts this file pins:

1. **Golden git fixtures.** ``_gitkit.init_repo`` materialises a repository from a
   process-wide template that was initialised once, so a fixture costs one filesystem
   copy and **zero** ``git`` subprocesses instead of 6-7 (~250 ms → ~20 ms on Windows).
   Copies must be complete, independent repositories (clean status, usable for
   ``git worktree add``), and identical layouts must reuse the same template.
2. **No submodule subprocess without ``.gitmodules``.** ``worktrees_git`` must never
   run ``git submodule status`` / ``git submodule update`` for an ordinary repository,
   including every worktree provision and every lane commit.
3. **Order independence.** A test that mutates process-global runtime state — runtime
   config, cold-session cache, suspended scopes, active lane leases and the
   ``subprocess.Popen`` capture patch, ``EVENT_HUB`` subscribers, the SQLite pool, or
   ``HERMES_HOME`` / ``HERMES_SWARM_DB_PATH`` — must leave nothing behind for the next
   test. Each ``*_polluter`` test does the damage; the ``test_*_is_clean_after_*``
   test that follows asserts the reset. The verifiers assert *absolute* cleanliness
   (probe ids absent, patch uninstalled), so they also pass when run alone or first.

No LLM calls; real throwaway repos and a throwaway bus store only.
"""

from __future__ import annotations

import os
import pathlib
import re
import subprocess
import sys
import tempfile
import time

import pytest

from _kit import PKG, load
from _gitkit import FILES_DOCS, GITIGNORE_MIN, git as _git, init_repo, template_build_count, git_spawn_count

bus = load("bus")
loop_driver = load("loop_driver")
rs = load("runtime_state")
proc_tree = load("_runner.proc_tree")
worktrees_git = load("_runner.worktrees_git")
hub = load("_hub.live_stream").EVENT_HUB

PROBE = "v27-wave1-probe"
PROBE_DB = os.path.join(tempfile.gettempdir(), "v27-wave1-probe-pool.db")
_HUB_SUB = "v27-wave1-probe-sub"
_HUB_SYNC_SUB = "v27-wave1-probe-sync-sub"


@pytest.fixture(scope="module", autouse=True)
def _drop_probe_store():
    yield
    for suffix in ("", "-wal", "-shm"):
        try:
            os.unlink(PROBE_DB + suffix)
        except OSError:
            pass


def _pool_conns() -> dict:
    mod = sys.modules.get(f"{PKG}._bus.pool")
    return getattr(getattr(mod, "_POOL", None), "conns", {}) or {}


# ── golden git fixtures ──────────────────────────────────────────────────────


def test_golden_repo_is_a_real_clean_one_commit_repository(tmp_path):
    repo = tmp_path / "repo"
    base_sha = init_repo(repo, files=FILES_DOCS, gitignore=GITIGNORE_MIN)

    assert re.fullmatch(r"[0-9a-f]{40}", base_sha), base_sha
    assert _git(repo, "rev-parse", "HEAD").stdout.strip() == base_sha
    assert _git(repo, "rev-list", "--count", "HEAD").stdout.strip() == "1"
    status = _git(repo, "status", "--porcelain=v1", "-uall")
    assert status.returncode == 0 and status.stdout.strip() == "", status.stdout
    assert _git(repo, "config", "user.email").stdout.strip() == "test@example.com"
    assert _git(repo, "config", "user.name").stdout.strip() == "Test User"
    assert (repo / "src" / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"
    assert (repo / "docs" / "readme.md").read_text(encoding="utf-8") == "# docs\n"
    assert (repo / ".gitignore").read_text(encoding="utf-8") == GITIGNORE_MIN

    # A copied template is a normal repository: native worktrees can branch from it.
    wt = tmp_path / "lane"
    add = _git(repo, "worktree", "add", "-B", "swarm/v27/lane", str(wt), "HEAD")
    assert add.returncode == 0, add.stderr
    assert (wt / "src" / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"


def test_golden_template_spawns_zero_git_processes_per_copy(tmp_path):
    """Identical layouts reuse one template; each copy is a filesystem copy, not a git run."""
    layout = {"only_v27_fixture.py": "ONLY = 1\n"}
    first = init_repo(tmp_path / "warm", files=layout, gitignore=None)

    builds_before = template_build_count()
    spawns_before = git_spawn_count()
    for idx in range(4):
        assert init_repo(tmp_path / f"copy{idx}", files=layout, gitignore=None) == first

    assert template_build_count() == builds_before, "a warm layout rebuilt its template"
    assert git_spawn_count() == spawns_before, "copying a golden repo spawned a git process"


def test_golden_copies_are_independent(tmp_path):
    a = tmp_path / "a"
    b = tmp_path / "b"
    sha_a = init_repo(a, files=FILES_DOCS, gitignore=GITIGNORE_MIN)
    sha_b = init_repo(b, files=FILES_DOCS, gitignore=GITIGNORE_MIN)
    assert sha_a == sha_b  # deterministic identity + dates

    (a / "src" / "app.py").write_text("VALUE = 'a'\n", encoding="utf-8")
    assert (b / "src" / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"
    assert _git(b, "status", "--porcelain=v1").stdout.strip() == ""

    # A copy is not a worktree of the template: committing in one never moves the other.
    assert _git(a, "add", "-A").returncode == 0
    assert _git(a, "commit", "-qm", "a").returncode == 0
    assert _git(b, "rev-parse", "HEAD").stdout.strip() == sha_b


# ── submodule fast path ──────────────────────────────────────────────────────


@pytest.fixture()
def git_calls(monkeypatch):
    """Record every ``worktrees_git._run_git`` argv the code under test issues."""
    calls: list[list[str]] = []
    real = worktrees_git._run_git

    def _spy(cwd, args, **kwargs):
        calls.append([str(a) for a in args])
        return real(cwd, args, **kwargs)

    monkeypatch.setattr(worktrees_git, "_run_git", _spy)
    return calls


def test_provision_and_commit_spawn_no_submodule_process_without_gitmodules(tmp_path, git_calls):
    repo = tmp_path / "repo"
    base_sha = init_repo(repo, files=FILES_DOCS, gitignore=GITIGNORE_MIN)
    assert not (repo / ".gitmodules").exists()

    prov = loop_driver.provision_worker_worktree(repo, tmp_path / "bus", "sw-v27-sub", "lane-1", base_sha)
    assert prov["ok"] is True, prov
    wt = pathlib.Path(prov["worktree_path"])
    assert not (wt / ".gitmodules").exists()
    (wt / "src" / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
    ok, sha, did_commit = loop_driver._stage_and_commit_worktree(str(wt), "v27: lane commit")
    assert ok is True and did_commit is True and len(sha) >= 7

    submodule_calls = [argv for argv in git_calls if "submodule" in argv]
    assert submodule_calls == [], f"submodule subprocess ran without .gitmodules: {submodule_calls}"
    assert worktrees_git._ensure_submodules(repo) == {"ok": True, "submodules": False, "initialised": []}
    assert worktrees_git._ensure_submodules(wt) == {"ok": True, "submodules": False, "initialised": []}


def test_ensure_submodules_is_a_pure_noop_without_gitmodules(tmp_path, git_calls):
    repo = tmp_path / "repo"
    init_repo(repo, files=FILES_DOCS, gitignore=GITIGNORE_MIN)
    before = len(git_calls)
    assert worktrees_git._has_gitmodules(repo) is False
    assert worktrees_git._ensure_submodules(repo)["ok"] is True
    assert len(git_calls) == before, f"no-op submodule probe ran git: {git_calls[before:]}"


# ── order independence: runtime config / cold sessions / suspended scopes ────


def test_polluter_runtime_state_and_caches(tmp_path):
    """Leave runtime config, a cold session, a suspended scope and a frozen budget behind."""
    rt = rs._rt
    rt.runtime_config["_v27_probe"] = "polluted"
    rt.known_cold_sessions[PROBE] = (time.time(), (0, 0), "probe.db")
    rt.suspended_scopes[PROBE] = True
    rt.budget_frozen_scopes[PROBE] = "budget exhausted"
    rt.activation_mode = os.environ.get("HERMES_SWARM_ACTIVATION_MODE", "auto")

    # Raw env writes (not monkeypatch): conftest must restore these on its own.
    os.environ["HERMES_HOME"] = str(tmp_path / "polluted-home")
    os.environ["HERMES_SWARM_DB_PATH"] = PROBE_DB

    assert rs._rt.runtime_config["_v27_probe"] == "polluted"


def test_runtime_caches_are_clean_after_polluter():
    rt = rs._rt
    assert "_v27_probe" not in rt.runtime_config
    assert PROBE not in rt.known_cold_sessions
    assert PROBE not in rt.suspended_scopes
    assert PROBE not in rt.budget_frozen_scopes
    # The env is restored to whatever the process had before the polluting test.
    assert os.environ.get("HERMES_SWARM_DB_PATH") != PROBE_DB
    assert "polluted-home" not in os.environ.get("HERMES_HOME", "")


# ── order independence: lane leases (no process-wide patch exists to leak) ────


def test_polluter_lane_lease_and_popen_patch():
    """Leave an open lane lease + its session env behind, and prove no Popen patch exists."""
    assert proc_tree.spawn_capture_active() is False
    lease = proc_tree.begin_lane_run(PROBE, PROBE, label="v27 probe lane")
    assert lease
    assert any(rec.get("scope_id") == PROBE for rec in proc_tree._ACTIVE_LANES.values())
    # v28 Wave 28.1B: attribution is the host-injected env, so the lease binds one for the
    # session and *nothing* patches ``subprocess.Popen`` (Catalog Rule 9).
    assert proc_tree.session_lane_env(PROBE).get("SWARM_LANE_ID") == f"{PROBE}:{PROBE}"
    assert proc_tree.spawn_capture_active() is False
    assert proc_tree.popen_patch_installed() is False
    assert not hasattr(proc_tree, "_ORIG_POPEN_INIT"), "the removed Popen patch must not come back"
    # Deliberately no end_lane_run(): that is exactly the leak the conftest must repair.


def test_lane_lease_and_popen_patch_are_clean_after_polluter():
    assert proc_tree.spawn_capture_active() is False
    assert proc_tree.popen_patch_installed() is False
    assert (
        getattr(subprocess.Popen.__init__, "__name__", "") != "_capturing_init"
    ), "a lane-attribution Popen patch survived teardown"
    assert not hasattr(proc_tree, "_ORIG_POPEN_INIT")
    # The leaked lease *and* the lane env it bound are both gone.
    assert [r for r in proc_tree._ACTIVE_LANES.values() if r.get("scope_id") == PROBE] == []
    assert proc_tree.session_lane_env(PROBE) == {}
    assert proc_tree.lane_env_snapshot() == {}
    assert PROBE not in (getattr(proc_tree._LANE_BINDING, "leases", None) or [])
    # A later lane turn must start from a clean registry, not inherit the probe lease.
    assert all(rec.get("scope_id") != PROBE for rec in proc_tree._ACTIVE_LANES.values())


# ── order independence: EVENT_HUB subscribers ────────────────────────────────


def test_polluter_event_hub_subscribers():
    sub_id, _queue = hub.subscribe(None)
    sync_id, _ev = hub.subscribe_sync(None)
    with hub._lock:
        hub._subs[_HUB_SUB] = hub._subs.pop(sub_id)
        hub._sync_subs[_HUB_SYNC_SUB] = hub._sync_subs.pop(sync_id)
    assert _HUB_SUB in hub._subs and _HUB_SYNC_SUB in hub._sync_subs


def test_event_hub_subscribers_are_clean_after_polluter():
    assert _HUB_SUB not in hub._subs
    assert _HUB_SYNC_SUB not in hub._sync_subs


# ── order independence: SQLite pool ──────────────────────────────────────────


def test_polluter_leaks_a_pooled_connection():
    conn = bus.connect(PROBE_DB)
    key = os.path.normcase(str(pathlib.Path(PROBE_DB).resolve()))
    assert key in _pool_conns(), sorted(_pool_conns())
    assert conn is not None


def test_pooled_connection_is_closed_and_forgotten_after_polluter():
    key = os.path.normcase(str(pathlib.Path(PROBE_DB).resolve()))
    assert key not in _pool_conns(), "a test's pooled SQLite handle survived into the next test"


def test_tempdir_and_gitkit_cleanup_stay_outside_repo_root(monkeypatch):
    """EL-13: tempdir never points into ``<REPO_ROOT>`` and ``_gitkit.cleanup_templates`` removes templates."""
    import _gitkit

    repo_root = os.path.normcase(os.path.realpath(str(pathlib.Path(__file__).resolve().parent.parent)))
    resolved_tmp = os.path.normcase(os.path.realpath(tempfile.gettempdir()))
    assert resolved_tmp != repo_root and not resolved_tmp.startswith(repo_root + os.sep), resolved_tmp

    # Even if env vars point into the checkout, _safe_temp_base rejects them.
    inside = os.path.join(repo_root, "tmp-bad")
    monkeypatch.setenv("TEMP", inside)
    monkeypatch.setenv("TMP", inside)
    monkeypatch.setenv("TMPDIR", inside)
    safe = os.path.normcase(os.path.realpath(_gitkit._safe_temp_base()))
    assert safe != repo_root and not safe.startswith(repo_root + os.sep), safe

    # Creating a template outside repo root and cleaning it up removes the directory.
    t_root, _sha = _gitkit._build_template({"probe.py": "X = 1\n"}, None)
    assert os.path.isdir(t_root)
    t_norm = os.path.normcase(os.path.realpath(t_root))
    assert not t_norm.startswith(repo_root + os.sep), t_root
    removed = _gitkit.cleanup_templates()
    assert removed >= 1
    assert not os.path.exists(t_root)
