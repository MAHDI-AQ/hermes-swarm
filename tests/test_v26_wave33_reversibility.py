"""v26.0 Wave 3.3 — reversibility, partial harvest, proof capsules and snapshots.

What this pins (``docs/v26/AUTONOMIC-V26`` section 3.3):

* ``undo_scope_git`` reverts exactly the recorded ``base..landed`` range and nothing else: a
  reset when ``HEAD`` is still the landed tip, a revert commit when the branch moved on, a typed
  refusal when the range is dirty/drifted, ``--keep`` leaves named paths alone, and unrelated
  uncommitted edits survive byte-for-byte;
* a paused scope can be resumed (``resume_paused_scope`` clears ``loop_spec.suspended``) or
  cancelled cleanly through the same functions the gateway route calls;
* ``harvest_partial`` commits verified lane branches first, writes an honest manifest naming what
  was *not* verified, then cancels while keeping the swarm database;
* the proof capsule is a single self-contained HTML file (no external requests), secret-redacted,
  carrying result, steps, verdicts, per-file diffs, cost/elapsed, deliverables and a replay
  command, and is registered as a gateway-served artifact;
* ``export_snapshot`` → ``import_snapshot`` is a lossless-enough round trip into a *new* scope.

Real temporary git repositories are used: no model, no subagent, no network.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from _kit import load

bus = load("bus")
tools = load("tools")
init = load("__init__")
commands = load("commands")
loop_driver = load("loop_driver")
lifecycle = load("_tools.scope_lifecycle")


# --------------------------------------------------------------------------- #
# Environment / git helpers
# --------------------------------------------------------------------------- #

_OWNER = "pri_w33"
_GIT_ENV = {
    "GIT_AUTHOR_NAME": "test",
    "GIT_AUTHOR_EMAIL": "test@example.com",
    "GIT_COMMITTER_NAME": "test",
    "GIT_COMMITTER_EMAIL": "test@example.com",
    "GIT_CONFIG_NOSYSTEM": "1",
}


def _git(repo: Path, *args: str) -> str:
    env = {**os.environ, **_GIT_ENV}
    res = subprocess.run(["git", *args], cwd=str(repo), capture_output=True, text=True, env=env, check=False)
    assert res.returncode == 0, f"git {' '.join(args)} failed: {res.stderr or res.stdout}"
    return (res.stdout or "").strip()


def _write(repo: Path, name: str, text: str) -> None:
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _init_repo(root: Path) -> str:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-q", "-b", "main")
    _write(root, "a.txt", "base-a\n")
    _write(root, "b.txt", "base-b\n")
    _write(root, "c.txt", "base-c\n")
    _write(root, "README.md", "# repo\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "base")
    return _git(root, "rev-parse", "HEAD")


@pytest.fixture()
def env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)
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


def _open_scope(conn, scope_id: str, repo: Path, *, loop_spec: dict | None = None) -> None:
    bus.scope_open(
        conn,
        root_swarm_id=scope_id,
        owner_session=_OWNER,
        tier="B",
        vision_anchor={"goal": f"Goal for {scope_id}"},
        loop_spec={"project_root": str(repo), **(loop_spec or {})},
        scope_id=scope_id,
    )


def _land(conn, scope_id: str, repo: Path, base: str, *, msg: str = "swarm: land work") -> str:
    """Commit one swarm change on top of ``base`` and record the range the way close does."""
    _write(repo, "a.txt", "swarm-a\n")
    _write(repo, "d.txt", "swarm-new\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", msg)
    landed = _git(repo, "rev-parse", "HEAD")
    bus.runtime_kv_set(conn, scope_id, "base_sha", base)
    bus.runtime_kv_set(conn, scope_id, "landed_sha", landed)
    return landed


# --------------------------------------------------------------------------- #
# Undo boundaries
# --------------------------------------------------------------------------- #


def test_undo_reset_reverts_only_swarm_paths_and_keeps_unrelated_dirty(env):
    conn, repo = env["conn"], env["tmp"] / "repo"
    base = _init_repo(repo)
    _open_scope(conn, "sw-undo-reset", repo)
    landed = _land(conn, "sw-undo-reset", repo, base)
    # The operator's unrelated, uncommitted work must survive untouched.
    _write(repo, "b.txt", "human-dirty-b\n")

    res = lifecycle.undo_scope_git(conn, "sw-undo-reset")

    assert res["ok"] is True, res
    assert res["method"] == "reset"
    assert _git(repo, "rev-parse", "HEAD") == base
    assert (repo / "a.txt").read_text(encoding="utf-8") == "base-a\n"
    assert not (repo / "d.txt").exists()
    assert (repo / "b.txt").read_text(encoding="utf-8") == "human-dirty-b\n"
    assert "b.txt" in res["unrelated_dirty"]
    assert res["unrelated_dirty_preserved"] is True
    # Nothing was lost: the old tip is reachable on the backup ref.
    assert _git(repo, "rev-parse", res["backup_ref"]) == landed
    assert _git(repo, "status", "--porcelain").strip() == "M b.txt"
    # A receipt artifact records exactly what happened.
    row = conn.execute(
        "SELECT name, body FROM artifacts WHERE scope_id=? AND name='undo-receipt.json'",
        ("sw-undo-reset",),
    ).fetchone()
    assert row is not None
    receipt = json.loads(row["body"])
    assert receipt["method"] == "reset" and receipt["head_after"] == base


def test_undo_refuses_dirty_swarm_path_and_keep_leaves_it_alone(env):
    conn, repo = env["conn"], env["tmp"] / "repo"
    base = _init_repo(repo)
    _open_scope(conn, "sw-undo-keep", repo)
    landed = _land(conn, "sw-undo-keep", repo, base)
    _write(repo, "a.txt", "human-wip-a\n")

    refused = lifecycle.undo_scope_git(conn, "sw-undo-keep")
    assert refused["ok"] is False
    assert refused["error_code"] == "dirty_swarm_paths"
    assert "a.txt" in refused["dirty_paths"]
    assert _git(repo, "rev-parse", "HEAD") == landed

    kept = lifecycle.undo_scope_git(conn, "sw-undo-keep", keep_paths=["a.txt"])
    assert kept["ok"] is True, kept
    assert "a.txt" in kept["kept_paths"]
    # The kept path keeps the human's bytes; the newly added file is reverted.
    assert (repo / "a.txt").read_text(encoding="utf-8") == "human-wip-a\n"
    assert not (repo / "d.txt").exists()
    assert _git(repo, "rev-parse", "HEAD") == base


def test_undo_uses_revert_commit_when_head_moved_on(env):
    conn, repo = env["conn"], env["tmp"] / "repo"
    base = _init_repo(repo)
    _open_scope(conn, "sw-undo-revert", repo)
    _land(conn, "sw-undo-revert", repo, base)
    # An unrelated commit lands after the swarm: history must not be rewritten.
    _write(repo, "notes.md", "later unrelated work\n")
    _git(repo, "add", "notes.md")
    _git(repo, "commit", "-q", "-m", "unrelated later commit")
    unrelated = _git(repo, "rev-parse", "HEAD")

    res = lifecycle.undo_scope_git(conn, "sw-undo-revert")

    assert res["ok"] is True, res
    assert res["method"] == "revert"
    assert _git(repo, "rev-parse", "HEAD") != unrelated
    assert _git(repo, "merge-base", "--is-ancestor", unrelated, "HEAD") == ""
    assert (repo / "notes.md").read_text(encoding="utf-8") == "later unrelated work\n"
    assert (repo / "a.txt").read_text(encoding="utf-8") == "base-a\n"
    assert not (repo / "d.txt").exists()


def test_undo_refuses_when_head_drifted_off_the_range(env):
    conn, repo = env["conn"], env["tmp"] / "repo"
    base = _init_repo(repo)
    _open_scope(conn, "sw-undo-drift", repo)
    _land(conn, "sw-undo-drift", repo, base)
    # Move to a different branch whose history is not a descendant of base.
    _git(repo, "checkout", "-q", "--orphan", "other")
    _git(repo, "rm", "-rq", "--cached", ".")
    _write(repo, "other.txt", "other root\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "other root commit")
    head = _git(repo, "rev-parse", "HEAD")

    res = lifecycle.undo_scope_git(conn, "sw-undo-drift")
    assert res["ok"] is False
    assert res["error_code"] in ("head_drifted", "not_linear")
    assert _git(repo, "rev-parse", "HEAD") == head


def test_undo_preserves_a_separate_integrate_branch(env):
    conn, repo = env["conn"], env["tmp"] / "repo"
    base = _init_repo(repo)
    _open_scope(conn, "sw-undo-int", repo)
    landed = _land(conn, "sw-undo-int", repo, base)
    integrate = "swarm/sw-undo-int/integrate"
    _git(repo, "branch", integrate, landed)
    _git(repo, "checkout", "-q", "main")

    res = lifecycle.undo_scope_git(conn, "sw-undo-int")

    assert res["ok"] is True and res["method"] == "reset"
    assert _git(repo, "rev-parse", "HEAD") == base
    # The integrate ref is not deleted or moved: the landed work stays addressable.
    assert _git(repo, "rev-parse", integrate) == landed


def test_undo_all_walks_landed_scopes(env):
    conn, repo = env["conn"], env["tmp"] / "repo"
    base = _init_repo(repo)
    _open_scope(conn, "sw-undo-all", repo)
    _land(conn, "sw-undo-all", repo, base)

    res = lifecycle.undo_scopes(conn, scope_id="sw-undo-all", all_scopes=True)
    assert res["ok"] is True
    assert res["count"] == 1
    assert _git(repo, "rev-parse", "HEAD") == base


def test_undo_dry_run_changes_nothing(env):
    conn, repo = env["conn"], env["tmp"] / "repo"
    base = _init_repo(repo)
    _open_scope(conn, "sw-undo-dry", repo)
    landed = _land(conn, "sw-undo-dry", repo, base)

    res = lifecycle.undo_scope_git(conn, "sw-undo-dry", dry_run=True)
    assert res["ok"] is True and res["method"] == "reset" and res["dry_run"] is True
    assert _git(repo, "rev-parse", "HEAD") == landed
    assert (repo / "a.txt").read_text(encoding="utf-8") == "swarm-a\n"


# --------------------------------------------------------------------------- #
# Pause / resume / cancel
# --------------------------------------------------------------------------- #


def test_pause_resume_clears_suspension_and_cancel_keeps_rows(env):
    conn, repo = env["conn"], env["tmp"] / "repo"
    _init_repo(repo)
    _open_scope(conn, "sw-paused", repo, loop_spec={"suspended": True, "primary_unlocked": True})
    bus.scope_set_watchdog_muted(conn, "sw-paused", True)
    bus.step_create(conn, "sw-paused", "lane-a", role_profile="coder")

    res = lifecycle.resume_paused_scope(conn, "sw-paused", actor_session=_OWNER, reason="test resume")
    assert res["ok"] is True and res["suspended"] is False
    scope = bus.scope_get(conn, "sw-paused")
    spec = json.loads(scope["loop_spec_json"])
    assert spec["suspended"] is False and spec["primary_unlocked"] is False
    assert bool(scope.get("watchdog_muted")) is False

    cancelled = bus.scope_cancel(conn, "sw-paused", reason="clean cancel from cockpit")
    assert cancelled.get("ok") is not False
    closed = bus.scope_get(conn, "sw-paused")
    assert closed["state"] == "cancelled" and closed["closed_by"] == "cancelled"
    # The database is kept for inspection: steps and the scope row still answer.
    steps = conn.execute("SELECT COUNT(*) FROM steps WHERE scope_id='sw-paused'").fetchone()[0]
    assert int(steps) == 1


# --------------------------------------------------------------------------- #
# Partial harvest
# --------------------------------------------------------------------------- #


def _lane(conn, scope_id: str, repo: Path, base: str, name: str, filename: str, status: str) -> int:
    branch = f"swarm/{scope_id}/{name}"
    _git(repo, "checkout", "-q", "-b", branch, base)
    _write(repo, filename, f"{name} work\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", f"{name}: implement")
    _git(repo, "checkout", "-q", "main")
    step_id = bus.step_create(conn, scope_id, name, role_profile="coder")
    conn.execute("UPDATE steps SET status=? WHERE scope_id=? AND step_id=?", (status, scope_id, step_id))
    conn.commit()
    bus.merge_queue_enqueue(conn, scope_id, step_id, name, branch, base)
    return step_id


def test_partial_harvest_commits_verified_lane_then_cancels_with_manifest(env):
    conn, repo = env["conn"], env["tmp"] / "repo"
    base = _init_repo(repo)
    _open_scope(conn, "sw-harvest", repo)
    _lane(conn, "sw-harvest", repo, base, "good", "good.txt", "done")
    _lane(conn, "sw-harvest", repo, base, "bad", "bad.txt", "failed")

    res = lifecycle.harvest_partial(conn, "sw-harvest", reason="mid-flight partial harvest")

    assert res["ok"] is True, res
    assert res["landed_count"] == 1
    assert res["unverified_count"] == 1
    assert (repo / "good.txt").is_file()
    assert not (repo / "bad.txt").exists()
    assert res["cancelled"] is True
    scope = bus.scope_get(conn, "sw-harvest")
    assert scope["state"] == "cancelled" and scope["closed_by"] == "cancelled"
    # Honest manifest artifact, kept alongside the rows it describes.
    assert res["manifest_artifact_id"] > 0
    row = conn.execute(
        "SELECT body FROM artifacts WHERE id=?", (res["manifest_artifact_id"],)
    ).fetchone()
    manifest = json.loads(row["body"])
    assert manifest["verified_count"] == 1 and manifest["unverified_count"] == 1
    assert any("bad" in str(item.get("branch") or item.get("lane")) for item in manifest["unverified"])
    assert conn.execute("SELECT COUNT(*) FROM steps WHERE scope_id='sw-harvest'").fetchone()[0] == 2


# --------------------------------------------------------------------------- #
# Proof capsule
# --------------------------------------------------------------------------- #


def _capsule_scope(conn, repo: Path) -> str:
    base = _init_repo(repo)
    sid = "sw-capsule"
    _open_scope(conn, sid, repo)
    landed = _land(conn, sid, repo, base)
    step = bus.step_create(conn, sid, "lane-a", role_profile="coder")
    conn.execute("UPDATE steps SET status='done', attempt=1 WHERE scope_id=? AND step_id=?", (sid, step))
    conn.commit()
    bus.artifact_add(
        conn,
        sid,
        "judge",
        "verdict",
        type_value="verdict",
        body="PASS: looks good",
        meta={"verdict": "PASS", "judge_session": "judge", "verifies": True},
        step_id=step,
    )
    bus.artifact_add(
        conn,
        sid,
        "coder",
        "evidence",
        type_value="evidence",
        body="pytest -q · 12 passed · sk-live-DEADBEEFDEADBEEF",
        meta={"cmd": "pytest -q", "exit_code": 0, "summary": "12 passed"},
        step_id=step,
    )
    conn.execute(
        "UPDATE scopes SET state='closed', closed_ts=?, summary='Capsule swarm finished. token sk-live-DEADBEEFDEADBEEF' WHERE scope_id=?",
        (time.time(), sid),
    )
    conn.commit()
    assert landed
    return sid


def test_proof_capsule_is_self_contained_redacted_and_served(env):
    conn, repo = env["conn"], env["tmp"] / "repo"
    sid = _capsule_scope(conn, repo)
    out_dir = env["tmp"] / "caps"

    res = lifecycle.export_capsule(conn, sid, out_dir=str(out_dir))

    assert res["ok"] is True, res
    html = Path(res["path"]).read_text(encoding="utf-8")
    assert html.startswith("<!doctype html>")
    # Standalone: no external stylesheet/font/image/script request of any kind.
    assert "http://" not in html and "https://" not in html
    assert "<script src" not in html and "<link " not in html
    # Contents the capsule contract promises.
    for needle in ("Independent verdicts", "Per-file diffs", "Replay", "Verification commands", "Capsule swarm finished."):
        assert needle in html
    assert "PASS" in html and "pytest -q" in html
    # Secrets never reach the file.
    assert "sk-live-DEADBEEFDEADBEEF" not in html
    assert "[redacted:openai_key]" in html
    # Registered as a gateway-served artifact with the exact bytes.
    assert res["artifact_id"] > 0
    row = conn.execute("SELECT mime_type, body FROM artifacts WHERE id=?", (res["artifact_id"],)).fetchone()
    assert row["mime_type"] == "text/html"
    assert str(row["body"]).startswith("<!doctype html>")
    assert res["download_url"].startswith("/api/plugins/hermes-swarm/artifact?artifact_id=")
    assert res["replay_command"].startswith("/swarm-replay sw-capsule:")


def test_completion_receipt_collects_range_checks_verdicts_and_cost(env):
    conn, repo = env["conn"], env["tmp"] / "repo"
    sid = _capsule_scope(conn, repo)
    receipt = lifecycle.build_completion_receipt(conn, sid)
    assert receipt["git"]["base_sha"] and receipt["git"]["landed_sha"]
    assert [f["path"] for f in receipt["git"]["files"]] == ["a.txt", "d.txt"]
    assert receipt["checks"][0]["cmd"] == "pytest -q" and receipt["checks"][0]["exit_code"] == 0
    assert receipt["verdicts"][0]["verdict"] == "PASS"
    assert receipt["cost"] == {"cost_usd": 0.0, "tokens": 0, "calls": 0}
    assert receipt["elapsed_s"] >= 0


# --------------------------------------------------------------------------- #
# Snapshot export / import
# --------------------------------------------------------------------------- #


def test_snapshot_roundtrip_creates_a_new_scope_without_touching_the_source(env):
    conn, repo = env["conn"], env["tmp"] / "repo"
    sid = _capsule_scope(conn, repo)
    exported = lifecycle.export_snapshot(conn, sid)
    assert exported["ok"] is True
    snap = exported["snapshot"]
    assert snap["schema"] == lifecycle._SNAPSHOT_SCHEMA
    assert exported["counts"]["steps"] == 1 and exported["counts"]["artifacts"] >= 2

    imported = lifecycle.import_snapshot(conn, snap, owner_session=_OWNER, new_scope_id="sw-capsule-copy")
    assert imported["ok"] is True, imported
    assert imported["scope_id"] == "sw-capsule-copy"
    assert imported["steps"] == 1
    assert imported["artifacts"] >= 2
    clone = bus.scope_get(conn, "sw-capsule-copy")
    assert json.loads(clone["vision_anchor_json"])["goal"] == "Goal for sw-capsule"
    clone_steps = conn.execute(
        "SELECT name, status FROM steps WHERE scope_id='sw-capsule-copy'"
    ).fetchall()
    assert [(r["name"], r["status"]) for r in clone_steps] == [("lane-a", "done")]
    # Source rows are untouched and a second export of the clone agrees on the shape.
    assert bus.scope_get(conn, sid)["state"] == "closed"
    again = lifecycle.export_snapshot(conn, "sw-capsule-copy")
    assert again["ok"] is True and again["counts"]["steps"] == 1

    rejected = lifecycle.import_snapshot(conn, {"schema": "nope"}, owner_session=_OWNER)
    assert rejected["ok"] is False and rejected["error_code"] == "bad_schema"


# --------------------------------------------------------------------------- #
# Commands surface
# --------------------------------------------------------------------------- #


def test_record_scope_git_landing_persists_range_receipt_and_toolchain(env):
    """Close-side helper: persist base→landed, emit the receipt, and promote verified facts."""
    conn, repo = env["conn"], env["tmp"] / "repo"
    base = _init_repo(repo)
    (repo / "pyproject.toml").write_text("[tool.pytest.ini_options]\naddopts='-q'\n", encoding="utf-8")
    _git(repo, "add", "pyproject.toml")
    _git(repo, "commit", "-q", "-m", "add pytest config")
    base = _git(repo, "rev-parse", "HEAD")
    _open_scope(conn, "sw-land", repo)
    landed = _land(conn, "sw-land", repo, base)

    out = lifecycle.record_scope_git_landing(
        conn, "sw-land", project_root=str(repo), base_sha=base, verified=True
    )
    assert out["ok"] is True
    assert out["base_sha"] == base and out["landed_sha"] == landed
    assert bus.runtime_kv_get(conn, "sw-land", "landed_sha") == landed
    assert out["receipt_artifact_id"] > 0
    assert out["receipt"]["git"]["files"]
    assert out["receipt"]["verified"] is True

    pb = lifecycle._bus_playbooks()
    assert pb is not None
    facts = pb.lookup_repo_toolchain(
        pb.resolve_db_path(lifecycle._t._canonical_bus_root_for_conn(conn)), pb.repo_key_for(repo)
    )
    assert facts is not None
    assert facts["package_manager"] == "pip" and facts["test_cmd"] == "pytest -q"

    # An unverified close records a receipt but teaches the playbook nothing new.
    conn.execute("UPDATE scopes SET state='open' WHERE scope_id='sw-land'")
    conn.commit()
    before = pb.lookup_repo_toolchain(
        pb.resolve_db_path(lifecycle._t._canonical_bus_root_for_conn(conn)), pb.repo_key_for(repo)
    )["hits"]
    lifecycle.record_scope_git_landing(
        conn, "sw-land", project_root=str(repo), base_sha=base, verified=False
    )
    after = pb.lookup_repo_toolchain(
        pb.resolve_db_path(lifecycle._t._canonical_bus_root_for_conn(conn)), pb.repo_key_for(repo)
    )["hits"]
    assert after == before


def test_gateway_actions_resume_undo_and_serve_the_capsule(tmp_path, monkeypatch):
    """`/say` drives resume_scope / undo_scope / export_capsule and `/artifact` serves the capsule."""
    pytest.importorskip("fastapi")
    from types import SimpleNamespace

    plugin_api = load("dashboard.plugin_api")
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    db = bus.db_path()
    conn = bus.connect(db)
    repo = tmp_path / "repo"
    base = _init_repo(repo)
    _open_scope(conn, "sw-gw-undo", repo, loop_spec={"suspended": True})
    _land(conn, "sw-gw-undo", repo, base)

    def _host(session_id: str):
        return SimpleNamespace(state=SimpleNamespace(session_id=session_id), headers={})

    try:
        resumed = plugin_api.say(
            {"viewer": _OWNER, "swarm": "sw-gw-undo", "scope_id": "sw-gw-undo", "action": "resume_scope"},
            request=_host(_OWNER),
        )
        assert resumed["ok"] is True, resumed
        assert resumed["suspended"] is False
        assert json.loads(bus.scope_get(conn, "sw-gw-undo")["loop_spec_json"])["suspended"] is False

        exported = plugin_api.say(
            {"viewer": _OWNER, "swarm": "sw-gw-undo", "scope_id": "sw-gw-undo", "action": "export_capsule"},
            request=_host(_OWNER),
        )
        assert exported["ok"] is True, exported
        art = plugin_api.artifact(artifact_id=exported["artifact_id"], viewer=_OWNER, request=_host(_OWNER))
        assert art["ok"] is True
        # The artifact route serves HTML as inert text (nosniff); the cockpit re-wraps it as a file.
        assert art["mime"] in ("text/html", "text/plain")
        assert str(art["text"]).startswith("<!doctype html>")
        assert exported["filename"].endswith(".html")

        undone = plugin_api.say(
            {"viewer": _OWNER, "swarm": "sw-gw-undo", "scope_id": "sw-gw-undo", "action": "undo_scope"},
            request=_host(_OWNER),
        )
        assert undone["ok"] is True, undone
        assert undone["method"] == "reset"
        assert _git(repo, "rev-parse", "HEAD") == base
    finally:
        bus.close_pooled(db)


def test_swarm_command_verbs_parse_and_render(monkeypatch):
    assert commands._reversibility_rest("undo --all --keep a.txt") == ("undo", "--all --keep a.txt")
    positional, flags = commands._split_rev_args("--all --keep a.txt,b.txt --json out dir")
    assert flags["all"] is True and flags["json"] is True
    assert flags["keep"] == ["a.txt", "b.txt"]
    assert positional == ["out", "dir"]
    assert commands._reversibility_rest("undo the tests") == ("undo", "the tests")
    assert commands._reversibility_rest("build a settings page") is None

    calls: dict[str, object] = {}

    class _FakeLifecycle:
        @staticmethod
        def undo_scopes(conn, **kwargs):
            calls["undo"] = kwargs
            return {
                "ok": True,
                "scopes": [
                    {
                        "ok": True,
                        "scope_id": "sw-cmd",
                        "method": "reset",
                        "reverted_count": 2,
                        "head_before": "a" * 40,
                        "head_after": "b" * 40,
                        "backup_ref": "swarm/sw-cmd/undo-backup",
                        "unrelated_dirty": ["b.txt"],
                        "unrelated_dirty_preserved": True,
                    }
                ],
            }

    monkeypatch.setattr(commands, "_scope_lifecycle_mod", lambda: _FakeLifecycle)
    monkeypatch.setattr(commands, "_reversibility_conn", lambda session, ref="": (object(), False, "sw-cmd", ""))
    monkeypatch.setattr(commands._rs, "_close_conn", lambda conn, **kw: None)

    text = commands._undo_text(None, "sess", "--all --keep a.txt")
    assert "sw-cmd" in text and "method reset" in text and "unrelated dirty changes preserved" in text
    assert calls["undo"]["all_scopes"] is True and calls["undo"]["keep_paths"] == ["a.txt"]
