"""v26.0 Wave 4 — the four SwarmBench production gaps that blocked a non-git/invisible run.

``docs/SWARMBENCH.md`` recorded these as findings rather than failures; each one is pinned here
so the behaviour cannot regress:

* a plain folder that merely *sits inside* a checkout is not a git work tree, so
  ``shadow_git.ensure_shadow_repo`` gives it a shadow repository instead of refusing (and a
  genuinely tracked subdirectory still refuses);
* ``shadow_git.undo`` is a restore, not a reset: paths the swarm added are removed (project root
  only) so the folder comes back byte-for-byte;
* ``undo_scope_git`` routes a non-git root through that shadow repository, so ``/swarm undo``
  works on a plain folder;
* ``harvest_partial`` names a lane that died before it produced a branch, instead of silently
  omitting work the operator still owes;
* the conflict chain's chained verifier becomes claimable once the refinery has submitted, so the
  chain can be claimed, verified and closed without forcing.

Real temporary git repositories and a real SQLite bus are used: no model, no subagent, no network.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path

import pytest

from _kit import load

bus = load("bus")
init = load("__init__")
tools = load("tools")
loop_driver = load("loop_driver")
lifecycle = load("_tools.scope_lifecycle")
shadow_git = load("_runner.shadow_git")
autonomic = load("_bus.autonomic")

_OWNER = "pri_w4"
_GIT_ENV = {
    "GIT_AUTHOR_NAME": "test",
    "GIT_AUTHOR_EMAIL": "test@example.com",
    "GIT_COMMITTER_NAME": "test",
    "GIT_COMMITTER_EMAIL": "test@example.com",
    "GIT_CONFIG_NOSYSTEM": "1",
}


# --------------------------------------------------------------------------- #
# Fixtures / helpers
# --------------------------------------------------------------------------- #
def _git(repo: Path, *args: str) -> str:
    env = {**os.environ, **_GIT_ENV}
    res = subprocess.run(["git", *args], cwd=str(repo), capture_output=True, text=True, env=env, check=False)
    assert res.returncode == 0, f"git {' '.join(args)} failed in {repo}: {res.stderr or res.stdout}"
    return (res.stdout or "").strip()


def _write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def _fingerprint(root: Path) -> dict[str, str]:
    """Bytes-per-path fingerprint (sha256), directories included, so a restore can be exact."""
    out: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if path.is_file():
            out[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
        elif path.is_dir():
            out[rel + "/"] = "dir"
    return out


@pytest.fixture()
def env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)
    monkeypatch.delenv("HERMES_SWARM_SHADOW_BUS_ROOT", raising=False)
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    monkeypatch.setattr(init, "_db_path", lambda: db)
    loop_driver.reset_runtime_for_start()
    tools.set_ctx(None)
    init._PLUGIN_CTX = None
    conn = bus.connect(db)
    try:
        yield {"tmp": tmp_path, "home": home, "db": db, "conn": conn}
    finally:
        tools.set_ctx(None)
        init._PLUGIN_CTX = None
        loop_driver.shutdown_runtime()
        loop_driver.reset_runtime_for_start()
        bus.close_pooled(db)


def _open_scope(conn, scope_id: str, project: Path) -> None:
    bus.scope_open(
        conn,
        root_swarm_id=scope_id,
        owner_session=_OWNER,
        tier="B",
        vision_anchor={"goal": f"Goal for {scope_id}"},
        loop_spec={"project_root": str(project)},
        scope_id=scope_id,
    )


def _init_repo(root: Path) -> str:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-q", "-b", "main")
    _write(root, "app.js", "export const a = 0;\n")
    _write(root, "README.md", "# repo\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "base")
    return _git(root, "rev-parse", "HEAD")


def _conflicted_scope(conn, sid: str) -> tuple[int, int]:
    """Two lanes that both wrote the same file and both parked on a merge conflict."""
    _open_scope(conn, sid, Path("/tmp/does-not-matter"))
    ids: list[int] = []
    for idx, lane in ((1, "ui"), (2, "api")):
        worker = f"w{idx}"
        bus.roster_upsert(conn, sid, worker, role_name=worker, role_profile="coder", parent_session="coord_x")
        st = bus.step_create(
            conn, sid, name=f"lane-{lane}", role_profile="coder", lane_key=f"lane-{lane}",
            work_packet={"objective": f"Rework {lane} half of shared.py", "allowed_paths": ["pkg/shared.py"]},
        )
        bus.step_claim_cas(conn, sid, worker, role_name=worker, step_id=st)
        bus.step_submit(conn, sid, st, worker, "done", summary=f"{lane} done",
                        files_changed=["pkg/shared.py"], git_tree_sha=f"t{idx}")
        bus.merge_queue_enqueue(conn, sid, st, f"lane-{lane}", f"swarm/{sid}/lane-{lane}", f"base{idx}")
        rows = bus.merge_queue_list(conn, sid)
        bus.merge_queue_update(conn, int(rows[-1]["id"]), state="conflict", conflict_files=["pkg/shared.py"])
        ids.append(int(st))
    return ids[0], ids[1]


def _step_row(conn, sid: str, step_id: int) -> dict:
    return dict(conn.execute("SELECT * FROM steps WHERE scope_id=? AND step_id=?", (sid, int(step_id))).fetchone())


# --------------------------------------------------------------------------- #
# 1. A plain folder inside a checkout still gets a shadow repository
# --------------------------------------------------------------------------- #
def test_plain_folder_inside_a_checkout_gets_a_shadow_repo(env):
    outer = env["tmp"] / "outer"
    _init_repo(outer)
    plain = outer / "scratch-notes"
    plain.mkdir()
    _write(plain, "notes.md", "# Topic\n")

    # The enclosing repository exists, but it does not own anything under this folder.
    assert shadow_git.is_git_work_tree(str(plain)) is False
    assert shadow_git.is_git_work_tree(str(outer)) is True

    info = shadow_git.ensure_shadow_repo(str(plain), str(env["tmp"] / "bus"), "sw-plain-inside")
    assert info["ok"] is True, info
    assert info["created"] is True
    assert not (plain / ".git").exists()  # never a .git in the user's folder
    assert info["head"]
    assert shadow_git.baseline_sha(info["git_dir"], str(plain)) == info["head"]

    _write(plain, "notes.md", "# Topic\n\n- more\n")
    assert "notes.md" in shadow_git.changed_paths(info["git_dir"], str(plain))["paths"]


def test_tracked_subdirectory_still_refuses_a_shadow_repo(env):
    outer = env["tmp"] / "outer"
    _init_repo(outer)
    _write(outer, "pkg/mod.py", "VALUE = 1\n")
    _git(outer, "add", "-A")
    _git(outer, "commit", "-q", "-m", "pkg")

    assert shadow_git.is_git_work_tree(str(outer / "pkg")) is True
    refused = shadow_git.ensure_shadow_repo(str(outer / "pkg"), str(env["tmp"] / "bus"), "sw-tracked-sub")
    assert refused["ok"] is False
    assert refused["error"] == "project root is already a git work tree"


# --------------------------------------------------------------------------- #
# 2. shadow_git.undo is an exact restore, not a reset
# --------------------------------------------------------------------------- #
def test_shadow_undo_removes_added_paths_and_restores_bytes(env):
    project = env["tmp"] / "plain"
    project.mkdir()
    _write(project, "notes.md", "# Plan\n\n- one\n")
    _write(project, "index.md", "# Index\n")
    _write(project, "deep/keep.txt", "keep me\n")
    (project / "node_modules" / "dep").mkdir(parents=True)
    _write(project, "node_modules/dep/index.js", "vendor\n")
    before = _fingerprint(project)

    info = shadow_git.ensure_shadow_repo(str(project), str(env["tmp"] / "bus"), "sw-undo-exact")
    assert info["ok"] is True, info

    # The swarm rewrote one file, deleted another and added two (one inside a new directory).
    _write(project, "notes.md", "# Plan\n\n- one\n- two (swarm)\n")
    (project / "index.md").unlink()
    _write(project, "summary.md", "# Summary\n\nswarm-authored\n")
    _write(project, "new/deep.txt", "deep\n")

    undone = shadow_git.undo(info["git_dir"], str(project), sha=shadow_git.baseline_sha(info["git_dir"], str(project)))
    assert undone["ok"] is True, undone
    assert sorted(undone["removed"]) == ["new/deep.txt", "summary.md"]
    assert _fingerprint(project) == before
    # Nothing outside the project root was touched, and ignored vendor trees are not "project content".
    assert (project / "node_modules/dep/index.js").read_text(encoding="utf-8") == "vendor\n"
    assert not (project / "new").exists()


# --------------------------------------------------------------------------- #
# 3. undo_scope_git routes a non-git root through the shadow repository
# --------------------------------------------------------------------------- #
def test_undo_scope_git_restores_a_non_git_scope_through_shadow_git(env):
    conn = env["conn"]
    project = env["tmp"] / "plain-scope"
    project.mkdir()
    _write(project, "notes.md", "# Plan\n")
    _write(project, "index.md", "# Index\n")
    sid = "sw-undo-nongit"
    _open_scope(conn, sid, project)
    # Tier-1 brain metadata under `.swarm/` is durable swarm state (shadow git excludes it),
    # so the pre-work snapshot is taken after scope setup.
    before = _fingerprint(project)
    bus_root = os.path.dirname(os.path.abspath(env["db"]))
    info = shadow_git.ensure_shadow_repo(str(project), bus_root, sid)
    assert info["ok"] is True, info

    _write(project, "notes.md", "# Plan\n\n- swarm\n")
    _write(project, "extra.md", "# Extra\n")
    (project / "index.md").unlink()

    res = lifecycle.undo_scope_git(conn, sid)
    assert res["ok"] is True, res
    assert res["shadow"] is True and res["method"] == "shadow-restore"
    assert sorted(res["removed"]) == ["extra.md"]
    assert _fingerprint(project) == before
    assert res["undo_artifact_id"] > 0
    row = conn.execute("SELECT body FROM artifacts WHERE id=?", (res["undo_artifact_id"],)).fetchone()
    receipt = json.loads(row["body"])
    assert receipt["method"] == "shadow-restore" and receipt["human_edits_detectable"] is False
    assert bus.runtime_kv_get(conn, sid, "last_undo", default=None)


def test_undo_scope_git_keeps_named_paths_in_a_non_git_scope(env):
    conn = env["conn"]
    project = env["tmp"] / "plain-keep"
    project.mkdir()
    _write(project, "a.txt", "v1\n")
    _write(project, "b.txt", "v1\n")
    sid = "sw-undo-keep-nongit"
    _open_scope(conn, sid, project)
    info = shadow_git.ensure_shadow_repo(str(project), os.path.dirname(os.path.abspath(env["db"])), sid)
    assert info["ok"] is True, info

    _write(project, "a.txt", "keep me\n")
    _write(project, "b.txt", "revert me\n")
    res = lifecycle.undo_scope_git(conn, sid, keep_paths=["a.txt"])
    assert res["ok"] is True, res
    assert res["kept_paths"] == ["a.txt"]
    assert (project / "a.txt").read_text(encoding="utf-8") == "keep me\n"
    assert (project / "b.txt").read_text(encoding="utf-8") == "v1\n"


def test_undo_scope_git_still_refuses_a_non_git_root_without_a_shadow_repo(env):
    conn = env["conn"]
    project = env["tmp"] / "no-shadow"
    project.mkdir()
    _write(project, "a.txt", "v1\n")
    sid = "sw-undo-no-shadow"
    _open_scope(conn, sid, project)

    res = lifecycle.undo_scope_git(conn, sid)
    assert res["ok"] is False
    assert res["error_code"] == "not_a_repo"


def test_undo_scope_git_still_uses_the_git_range_for_a_tracked_subdirectory(env):
    """A scope rooted inside a real repository keeps the historical base..landed undo."""
    conn = env["conn"]
    repo = env["tmp"] / "repo-sub"
    base = _init_repo(repo)
    _write(repo, "docs/doc.md", "v1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "docs")
    base = _git(repo, "rev-parse", "HEAD")
    sid = "sw-undo-subdir"
    _open_scope(conn, sid, repo / "docs")

    _write(repo, "docs/doc.md", "v2 (swarm)\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "swarm: land work")
    landed = _git(repo, "rev-parse", "HEAD")
    bus.runtime_kv_set(conn, sid, "base_sha", base)
    bus.runtime_kv_set(conn, sid, "landed_sha", landed)

    res = lifecycle.undo_scope_git(conn, sid)
    assert res["ok"] is True, res
    assert res.get("shadow") is not True
    assert res["method"] == "reset"
    assert _git(repo, "rev-parse", "HEAD") == base
    assert (repo / "docs/doc.md").read_text(encoding="utf-8") == "v1\n"


# --------------------------------------------------------------------------- #
# 4. harvest_partial names a lane that never produced a branch
# --------------------------------------------------------------------------- #
def test_harvest_partial_names_a_lane_that_produced_no_branch(env):
    conn = env["conn"]
    repo = env["tmp"] / "repo"
    base = _init_repo(repo)
    sid = "sw-harvest-branchless"
    _open_scope(conn, sid, repo)

    # One verified lane with a real branch on the queue...
    good_branch = f"swarm/{sid}/good"
    _git(repo, "checkout", "-q", "-b", good_branch, base)
    _write(repo, "good.txt", "good work\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "good: implement")
    _git(repo, "checkout", "-q", "main")
    good = bus.step_create(conn, sid, "good", role_profile="coder")
    conn.execute("UPDATE steps SET status='done' WHERE scope_id=? AND step_id=?", (sid, good))
    conn.commit()
    bus.merge_queue_enqueue(conn, sid, good, "good", good_branch, base)

    # ...and one lane that blocked before it ever produced a branch.
    stalled = bus.step_create(conn, sid, "doc", role_profile="coder")
    conn.execute("UPDATE steps SET status='skipped' WHERE scope_id=? AND step_id=?", (sid, stalled))
    conn.commit()

    res = lifecycle.harvest_partial(conn, sid, reason="operator froze the doc lane")
    assert res["ok"] is True, res
    assert res["landed_count"] == 1
    owed = [item for item in res["unverified"] if str(item.get("lane")) == "doc"]
    assert owed, res["unverified"]
    assert owed[0]["queue_state"] == "no_branch"
    assert owed[0]["step_id"] == stalled
    assert "no branch" in owed[0]["reason"]
    manifest = json.loads(conn.execute("SELECT body FROM artifacts WHERE id=?", (res["manifest_artifact_id"],)).fetchone()["body"])
    assert any(str(item.get("lane")) == "doc" for item in manifest["unverified"])
    assert any("doc" in str(item.get("title")) for item in manifest["follow_ups"])


# --------------------------------------------------------------------------- #
# 5. The conflict chain's chained verifier is claimable and verifiable
# --------------------------------------------------------------------------- #
def test_conflict_chain_verifier_is_released_once_the_refinery_submits(env):
    conn = env["conn"]
    sid = "sw-conflict-claimable"
    _conflicted_scope(conn, sid)
    chain = autonomic.ensure_conflict_refinery(conn, sid, strict=True)
    ref_id, ver_id = int(chain["refinery_step_id"]), int(chain["verifier_step_id"])
    assert json.loads(_step_row(conn, sid, ver_id)["depends_on_json"]) == [ref_id]

    # Before the refinery submits, the verifier is correctly not ready.
    early = autonomic.reconcile_conflict_chain(conn, sid, strict=True)
    assert early["verifier_ready"]["reason"] == "refinery_not_submitted"

    bus.roster_upsert(conn, sid, "ref_x", role_name="refinery-conflict", role_profile="refinery", parent_session="coord_x")
    claimed = bus.step_claim_cas(conn, sid, "ref_x", role_name="refinery-conflict", step_id=ref_id)
    assert claimed is not None and claimed["status"] == "active"
    bus.step_submit(conn, sid, ref_id, "ref_x", "done", summary="integrated both halves")
    # A strict refinery parks on `waiting` until the verdict only the chained verifier can give.
    assert _step_row(conn, sid, ref_id)["status"] == "waiting"

    reconciled = autonomic.reconcile_conflict_chain(conn, sid, strict=True)
    ready = reconciled["verifier_ready"]
    assert ready["promoted"] is True and ready["verifier_step_id"] == ver_id
    assert json.loads(_step_row(conn, sid, ver_id)["depends_on_json"]) == []

    bus.roster_upsert(conn, sid, "judge_i", role_name="verify-integrate", role_profile="verifier", parent_session="coord_x")
    verify_claim = bus.step_claim_cas(conn, sid, "judge_i", role_name="verify-integrate", step_id=ver_id)
    assert verify_claim is not None, "the chained verifier must be claimable"
    assert verify_claim["status"] == "active"

    # Idempotent: a second reconcile never re-promotes or re-writes the released step.
    again = autonomic.promote_chained_verifier(conn, sid)
    assert again["promoted"] is False and again["reason"] == "verifier_not_pending"

    bus.step_submit(conn, sid, ver_id, "judge_i", "done", summary="resolve verified on the integrate branch")
    bus.verdict_record(conn, sid, ref_id, 1, "judge_i", "PASS", "both halves coherent")
    settled = autonomic.reconcile_conflict_chain(conn, sid, strict=True)
    assert settled["reason"] == "conflict_settled" and settled["settled"] == 2
    assert [row["state"] for row in bus.merge_queue_list(conn, sid)] == ["merged", "merged"]
    assert _step_row(conn, sid, ref_id)["status"] == "done"


def test_conflict_chain_is_claimable_when_repaired_through_re_ensure(env):
    """The idempotent re-entry path releases the verifier too (no driver reconcile required)."""
    conn = env["conn"]
    sid = "sw-conflict-reensure"
    _conflicted_scope(conn, sid)
    chain = autonomic.ensure_conflict_refinery(conn, sid, strict=True)
    ref_id, ver_id = int(chain["refinery_step_id"]), int(chain["verifier_step_id"])
    bus.roster_upsert(conn, sid, "ref_y", role_name="refinery-conflict", role_profile="refinery", parent_session="coord_x")
    bus.step_claim_cas(conn, sid, "ref_y", role_name="refinery-conflict", step_id=ref_id)
    bus.step_submit(conn, sid, ref_id, "ref_y", "done", summary="integrated")

    again = autonomic.ensure_conflict_refinery(conn, sid, strict=True)
    assert again["created"] is False and again["already"] is True
    assert again["verifier_ready"]["promoted"] is True
    assert json.loads(_step_row(conn, sid, ver_id)["depends_on_json"]) == []
