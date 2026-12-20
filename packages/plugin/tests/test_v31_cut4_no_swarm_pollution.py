"""Cut 4 — zero ``.swarm/`` pollution inside clean deliverable repositories.

Hermetic tests with throwaway ``HERMES_HOME`` and temp project directories:

- Clean repo (no pre-existing ``.swarm/``): ``layout.external_scope_state_dir``,
  ``layout.resolve_swarm_dir``, ``layout.brain_dir``, ``layout.ensure_project_brain``,
  ``live_wiring.run_close_time_hooks`` (``close_hooks`` + ``wiki``),
  ``_spaces.wiki.resolve_swarm_dir``, ``_runner.spawn._brain_prepare_launch``, and
  ``_devops.container_lease.ComposeLease`` all resolve/write under
  ``$HERMES_HOME/plugins/hermes-swarm/state/...`` and leave zero ``.swarm/`` inside
  the repo.
- Existing ``.swarm/`` or ``in_repo_state=True``: keeps using ``<project_root>/.swarm/``
  cleanly (preserving explicit ``/swarm init`` and existing repos/tests).
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import types
from pathlib import Path

import pytest

from _kit import load

load("runtime_state")
layout = load("_brain.layout")
ledger = load("_brain.ledger")
shift_ritual = load("_brain.shift_ritual")
live_wiring = load("_hooks.live_wiring")
wiki = load("_spaces.wiki")
cascade = load("_spaces.cascade")
spawn = load("_runner.spawn")
container_lease = load("_devops.container_lease")


@pytest.fixture()
def isolated_env(tmp_path, monkeypatch):
    home = tmp_path / "hermes_home"
    home.mkdir(parents=True, exist_ok=True)
    repo = tmp_path / "deliverable_repo"
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "README.md").write_text("# clean deliverable\n", encoding="utf-8")
    for var in (
        "HERMES_SWARM_DATA_DIR",
        "HERMES_SWARM_PROJECT_STORAGE",
        "HERMES_SWARM_DB_PATH",
        "HERMES_SWARM_DB",
        "HERMES_SWARM_BUS_DB",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("HERMES_HOME", str(home))
    return {"home": home, "repo": repo, "tmp": tmp_path}


def _expected_project_state_dir(home: Path, repo: Path) -> Path:
    resolved = os.path.normcase(os.path.realpath(str(repo)))
    h12 = hashlib.sha256(resolved.encode("utf-8", "replace")).hexdigest()[:12]
    return home / "plugins" / "hermes-swarm" / "state" / "projects" / h12


def _make_scope_conn(tmp_path: Path, scope_id: str, project_root: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(tmp_path / f"{scope_id}.db"))
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE scopes ("
        " scope_id TEXT PRIMARY KEY,"
        " owner_session TEXT DEFAULT '',"
        " loop_spec_json TEXT DEFAULT '{}',"
        " oracle_manifest_json TEXT DEFAULT '{}'"
        ")"
    )
    conn.execute(
        "INSERT INTO scopes(scope_id, owner_session, loop_spec_json) VALUES (?, ?, ?)",
        (scope_id, "sess-owner", json.dumps({"project_root": str(project_root)})),
    )
    conn.commit()
    return conn


def test_clean_repo_routes_layout_and_brain_to_external_state_dir(isolated_env):
    home = isolated_env["home"]
    repo = isolated_env["repo"]

    ext_scope = layout.external_scope_state_dir(scope_id="sw-clean-1", project_root=repo)
    assert ext_scope == home / "plugins" / "hermes-swarm" / "state" / "scopes" / "sw-clean-1"

    ext_proj = layout.external_scope_state_dir(scope_id=None, project_root=repo)
    assert ext_proj == _expected_project_state_dir(home, repo)

    assert layout.resolve_swarm_dir(repo) == ext_proj
    assert layout.resolve_swarm_dir(repo, "sw-clean-1") == ext_scope
    assert layout.brain_dir(repo) == ext_proj / "brain"
    assert layout.brain_dir(repo, "sw-clean-1") == ext_scope / "brain"

    # Resolvers are pure: nothing created anywhere yet.
    assert not (repo / ".swarm").exists()
    assert not ext_scope.exists()
    assert not ext_proj.exists()

    # ensure_project_brain writes Tier 1 externally and leaves the repo untouched.
    info = layout.ensure_project_brain(repo, primary_session="sess-1", domain="core", scope_id="sw-clean-1")
    assert info["ok"] is True
    assert Path(info["brain_dir"]) == ext_scope / "brain"
    assert (ext_scope / "brain" / "NORTH_STAR.md").is_file()
    assert (ext_scope / "brain" / "HANDOVER.md").is_file()
    assert (ext_scope / "brain" / "ledger.json").is_file()
    assert (ext_scope / "brain" / "domains" / "core" / "BRIEF.md").is_file()
    assert not (repo / ".swarm").exists()

    # Single-writer ownership still resolves for external brain paths.
    assert layout.owner_for(ext_scope / "brain" / "NORTH_STAR.md") == "primary"
    assert layout.owner_for(ext_scope / "brain" / "ledger.json") == "ledger"
    assert layout.owner_for(ext_scope / "brain" / "domains" / "core" / "BRIEF.md") == "domain:core"

    # Re-resolving an external state dir or its brain dir is idempotent.
    assert layout.resolve_swarm_dir(ext_scope) == ext_scope
    assert layout.resolve_swarm_dir(ext_scope / "brain") == ext_scope
    assert layout.brain_dir(ext_scope / "brain") == ext_scope / "brain"
    assert layout.resolve_brain_dir(ext_scope) == ext_scope / "brain"

    # Ledger & shift-start packet resolve externally on clean repos.
    assert ledger.ledger_path(repo) == ext_proj / "brain" / "ledger.json"
    assert shift_ritual.shift_start_packet(repo) == ""
    assert not (repo / ".swarm").exists()


def test_clean_repo_close_hooks_and_wiki_write_externally(isolated_env, monkeypatch):
    home = isolated_env["home"]
    repo = isolated_env["repo"]
    scope_id = "sw-close-clean"
    conn = _make_scope_conn(isolated_env["tmp"], scope_id, repo)
    try:
        # Disable async steward thread for deterministic hermetic test.
        monkeypatch.setattr(live_wiring, "steward_post_close_dispatch", lambda *a, **kw: {"ok": True, "skipped": True})
        out = live_wiring.run_close_time_hooks(conn, scope_id, result={"verified": True, "summary": "all good"})
    finally:
        conn.close()

    expected_scope_dir = home / "plugins" / "hermes-swarm" / "state" / "scopes" / scope_id
    expected_proj_dir = _expected_project_state_dir(home, repo)
    report_path = Path(out["report_path"])
    assert report_path == expected_scope_dir / "close_hooks" / f"{scope_id}.json"
    assert report_path.is_file()

    assert out["wiki"]["ok"] is True
    wiki_index = Path(out["wiki"]["path"])
    # Phase B 2-tier layout: wiki/INDEX.md is project-durable so /swarm onboard reads across scopes.
    assert wiki_index == expected_proj_dir / "wiki" / "INDEX.md"
    assert wiki_index.is_file()
    assert scope_id in wiki_index.read_text(encoding="utf-8")

    # Zero .swarm/ pollution inside the deliverable repo.
    assert not (repo / ".swarm").exists()
    assert [p.name for p in repo.iterdir()] == ["README.md"]

    # Direct wiki.resolve_swarm_dir on clean repo (with and without scope_id).
    assert wiki.resolve_swarm_dir(project_root=repo) == expected_proj_dir
    assert wiki.resolve_swarm_dir(project_root=repo, scope_id=scope_id) == expected_scope_dir


def test_clean_repo_spawn_and_container_lease_write_externally(isolated_env, monkeypatch):
    home = isolated_env["home"]
    repo = isolated_env["repo"]
    scope_id = "sw-spawn-clean"

    # Spawn fallback path when ensure_project_brain returns no path.
    fake_profile = types.SimpleNamespace(name="coder", can_manage=False, can_judge=False)
    monkeypatch.setattr(
        spawn,
        "_brain_modules",
        lambda: {"layout": layout},
    )
    monkeypatch.setattr(
        spawn,
        "_brain_invoke",
        lambda fn, kwargs, fallback_args=(): {} if fn is layout.ensure_project_brain else None,
    )
    # Create .git/info to verify spawn does NOT pollute .git/info/exclude for external brain.
    git_info = repo / ".git" / "info"
    git_info.mkdir(parents=True, exist_ok=True)
    info = spawn._brain_prepare_launch(
        conn=None,
        scope={"owner_session": "sess-1"},
        scope_id=scope_id,
        step={"step_id": 1},
        profile=fake_profile,
        lane_key="coder-1",
        workstream="core",
        project_root=str(repo),
        attempt=1,
    )
    expected_dir = home / "plugins" / "hermes-swarm" / "state" / "scopes" / scope_id
    assert Path(info["project_dir"]) == expected_dir / "brain"
    assert not (repo / ".swarm").exists()
    assert not (git_info / "exclude").exists()

    # ComposeLease default port lease DB routes externally when cwd is a clean repo.
    monkeypatch.chdir(repo)
    lease = container_lease.ComposeLease(scope_id, "ws-1", probe=lambda _p: True, runner=lambda *a, **kw: {"ok": True})
    with lease:
        assert Path(lease.manager.db_path) == expected_dir / "port_leases.sqlite"
        assert Path(lease.manager.db_path).is_file()
    assert not (repo / ".swarm").exists()


def test_preexisting_swarm_dir_or_in_repo_opt_in_preserves_in_repo_paths(isolated_env, monkeypatch):
    home = isolated_env["home"]
    repo = isolated_env["repo"]

    # Explicit opt-in returns <repo>/.swarm even when absent.
    assert layout.resolve_swarm_dir(repo, in_repo_state=True) == repo / ".swarm"
    assert layout.brain_dir(repo, in_repo_state=True) == repo / ".swarm" / "brain"
    assert wiki.resolve_swarm_dir(project_root=repo, in_repo_state=True) == repo / ".swarm"
    assert not (repo / ".swarm").exists()

    # Pre-existing <repo>/.swarm/ preserves in-repo routing for every surface.
    (repo / ".swarm").mkdir()
    assert layout.resolve_swarm_dir(repo) == repo / ".swarm"
    assert layout.resolve_swarm_dir(repo, "sw-existing") == repo / ".swarm"
    assert layout.brain_dir(repo) == repo / ".swarm" / "brain"
    assert wiki.resolve_swarm_dir(project_root=repo) == repo / ".swarm"
    assert wiki.resolve_swarm_dir(project_root=repo, scope_id="sw-existing") == repo / ".swarm"
    assert cascade.resolve_swarm_dir(repo, project_storage="project_dir") == repo / ".swarm"
    assert cascade.resolve_swarm_dir(repo, in_repo_state=False) == _expected_project_state_dir(home, repo)

    scope_id = "sw-existing"
    conn = _make_scope_conn(isolated_env["tmp"], scope_id, repo)
    try:
        monkeypatch.setattr(live_wiring, "steward_post_close_dispatch", lambda *a, **kw: {"ok": True, "skipped": True})
        out = live_wiring.run_close_time_hooks(conn, scope_id, result={"verified": True})
    finally:
        conn.close()
    assert Path(out["report_path"]) == repo / ".swarm" / "close_hooks" / f"{scope_id}.json"
    assert Path(out["wiki"]["path"]) == repo / ".swarm" / "wiki" / "INDEX.md"

    # ComposeLease also respects pre-existing <cwd>/.swarm/.
    monkeypatch.chdir(repo)
    lease = container_lease.ComposeLease(scope_id, "ws-1", probe=lambda _p: True, runner=lambda *a, **kw: {"ok": True})
    with lease:
        assert Path(lease.manager.db_path) == repo / ".swarm" / "port_leases.sqlite"
