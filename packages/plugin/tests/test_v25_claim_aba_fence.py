"""v25 shared-repo claim fence: ABA / lost-update regression tests.

``claim_conflicts_prefix`` only sees *live* holders, so a worker whose lease
expired during a long build -- while a peer took the path, edited it and released
it -- used to see zero conflicts on its delayed write and overwrite the peer's
work.  These tests pin the affirmative ownership fence (``claim_fence_check``),
its typed refusals, the auto-acquire escape hatch, and the active-turn heartbeat
that keeps a healthy long build's lease alive.

No LLM calls; throwaway repos and a throwaway bus store only.
"""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import time

import pytest

from _kit import load

bus = load("bus")
loop_driver = load("loop_driver")
init = load("__init__")
tools = load("tools")
pre_tool = load("_hooks.pre_tool")


# ── harness ──────────────────────────────────────────────────────────────────

@pytest.fixture()
def env(tmp_path, monkeypatch):
    hh = tmp_path / "hermes-home"
    la = tmp_path / "localappdata"
    hh.mkdir(parents=True, exist_ok=True)
    la.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(hh))
    monkeypatch.setenv("LOCALAPPDATA", str(la))
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    conn = bus.connect(db)
    yield tmp_path, conn, db
    bus.close_pooled(db)


def _repo(path: pathlib.Path) -> str:
    (path / "src").mkdir(parents=True, exist_ok=True)
    (path / "src" / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    (path / "docs").mkdir(exist_ok=True)
    (path / "docs" / "readme.md").write_text("# docs\n", encoding="utf-8")
    return ""


def _git(cwd: pathlib.Path | str, *args: str) -> subprocess.CompletedProcess[str]:
    cmd = ["git"]
    if os.name == "nt":
        cmd.extend(["-c", "core.longpaths=true"])
    cmd.extend(["-C", str(cwd), *args])
    return subprocess.run(cmd, capture_output=True, text=True, check=False)


def _init_git_repo(path: pathlib.Path) -> str:
    path.mkdir(parents=True, exist_ok=True)
    assert _git(path, "init").returncode == 0
    assert _git(path, "config", "user.email", "test@example.com").returncode == 0
    assert _git(path, "config", "user.name", "Test User").returncode == 0
    (path / "src").mkdir(exist_ok=True)
    (path / "src" / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    assert _git(path, "add", ".").returncode == 0
    assert _git(path, "commit", "-m", "init").returncode == 0
    return _git(path, "rev-parse", "HEAD").stdout.strip()


def _open_scope(conn, scope: str, repo: pathlib.Path, *, base_sha: str = "") -> None:
    bus.scope_open(
        conn,
        root_swarm_id=scope,
        scope_id=scope,
        owner_session="owner_fence",
        vision_anchor="claim aba fence",
        loop_spec={"project_root": str(repo), "base_sha": base_sha},
    )


def _lane(conn, scope: str, session: str, repo: pathlib.Path, *, allowed=None,
          read_only: bool = False, worktree_path: str = "", started_ts: float | None = None) -> int:
    """Create a shared-repo (or worktree) lane member + step for `session`."""
    allowed_paths = allowed or ["src/**"]
    packet = {"allowed_paths": allowed_paths, "project_root": str(repo)}
    if read_only:
        packet["read_only"] = True
    if worktree_path:
        packet["worktree_path"] = worktree_path
    bus.roster_upsert(
        conn, scope, session, role_name=f"lane-{session}", role_profile="coder",
        state="active", worktree_path=worktree_path, allowed_paths=allowed_paths,
    )
    step = bus.step_create(conn, scope, f"lane-{session}", role_profile="coder",
                           lane_key=f"lane-{session}", work_packet=packet)
    conn.execute(
        "UPDATE steps SET status='active', child_session=?, started_ts=? WHERE scope_id=? AND step_id=?",
        (session, float(started_ts if started_ts is not None else time.time() - 30.0), scope, step),
    )
    conn.commit()
    return step


def _claim(conn, scope: str, repo: pathlib.Path, item: str, holder: str, ttl: int = 600):
    return bus.claim_upsert(conn, scope, str(repo / item) if not os.path.isabs(item) else item, holder, ttl=ttl)


def _expire(conn, scope: str, item: str) -> None:
    """Force a lease dead and let the real sweep record the expiration."""
    norm = bus.normalize_claim_item(item)
    conn.execute("UPDATE claims SET expires_ts=? WHERE scope_id=? AND item=?", (time.time() - 5.0, scope, norm))
    conn.commit()
    bus.sweep_expired_claims(conn, scope, now=time.time())


def _write(conn, session: str, target: pathlib.Path):
    return init._on_pre_tool_call(
        tool_name="write_file",
        args={"path": str(target), "content": "VALUE = 2\n"},
        session_id=session,
    )


def _claim_rows(conn, scope: str, item: str):
    return conn.execute(
        "SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=? AND item=?",
        (scope, bus.normalize_claim_item(item)),
    ).fetchall()


# ── the ABA trace ────────────────────────────────────────────────────────────

def test_aba_expired_lease_peer_take_and_release_blocks_stale_write(env):
    """A's lease expires, B takes/edits/releases, then A's delayed write must be refused."""
    base, conn, _db = env
    repo = base / "repo-aba"
    _repo(repo)
    scope = "sw-aba-1"
    _open_scope(conn, scope, repo)
    app = repo / "src" / "app.py"
    _lane(conn, scope, "cs_a", repo)
    _lane(conn, scope, "cs_b", repo)

    # A holds the lane (spawn prebind), then its lease silently expires mid-build.
    assert _claim(conn, scope, repo, "src/app.py", "cs_a", ttl=600)["ok"] is True
    _expire(conn, scope, str(app))
    # B is prebound after the expiry, edits, and releases the path.
    assert _claim(conn, scope, repo, "src/app.py", "cs_b", ttl=600)["ok"] is True
    assert bus.claim_release(conn, scope, str(app), "cs_b")["ok"] is True

    # No live holder exists any more: the old conflict check saw nothing here.
    assert bus.claim_conflicts_prefix(conn, scope, "cs_a", [str(app)]) == []

    res = _write(conn, "cs_a", app)
    assert isinstance(res, dict) and res.get("action") == "block", res
    text = json.dumps(res).lower()
    assert "stale_lease_gen" in text, res
    assert "re-read" in text or "re-claim" in text, res


def test_claim_not_held_blocks_a_writer_that_never_held_the_path(env):
    """A caller that never claimed a path must not silently write over a peer's finished work."""
    base, conn, _db = env
    repo = base / "repo-notheld"
    _repo(repo)
    scope = "sw-aba-2"
    _open_scope(conn, scope, repo)
    app = repo / "src" / "app.py"
    _lane(conn, scope, "cs_a", repo, allowed=["src/**"])
    _lane(conn, scope, "cs_b", repo, allowed=["src/**"])

    assert _claim(conn, scope, repo, "src/app.py", "cs_b", ttl=600)["ok"] is True
    assert bus.claim_release(conn, scope, str(app), "cs_b")["ok"] is True

    res = _write(conn, "cs_a", app)
    assert isinstance(res, dict) and res.get("action") == "block", res
    text = json.dumps(res).lower()
    assert "claim_not_held" in text, res
    assert "stale_lease_gen" not in text, res


def test_released_history_before_attempt_start_does_not_block(env):
    """A peer release from before this attempt started is not a conflict."""
    base, conn, _db = env
    repo = base / "repo-window"
    _repo(repo)
    scope = "sw-aba-3"
    _open_scope(conn, scope, repo)
    app = repo / "src" / "app.py"
    _lane(conn, scope, "cs_a", repo)

    assert _claim(conn, scope, repo, "src/app.py", "cs_b", ttl=600)["ok"] is True
    assert bus.claim_release(conn, scope, str(app), "cs_b")["ok"] is True
    # Rewrite the attempt start past the peer's history, as a fresh attempt would.
    conn.execute(
        "UPDATE roster SET started_ts=? WHERE scope_id=? AND child_session=?",
        (time.time() + 1.0, scope, "cs_a"),
    )
    conn.execute(
        "UPDATE steps SET started_ts=? WHERE scope_id=? AND child_session=?",
        (time.time() + 1.0, scope, "cs_a"),
    )
    conn.commit()

    assert _write(conn, "cs_a", app) is None
    rows = _claim_rows(conn, scope, str(app))
    assert rows and rows[0]["holder_session"] == "cs_a"


# ── healthy in-lane writes ───────────────────────────────────────────────────

def test_in_lane_write_is_allowed_and_heartbeat_renews_the_lease(env):
    """A live lane lease is renewed (not re-created) and the write proceeds untouched."""
    base, conn, _db = env
    repo = base / "repo-live"
    _repo(repo)
    scope = "sw-aba-4"
    _open_scope(conn, scope, repo)
    app = repo / "src" / "app.py"
    _lane(conn, scope, "cs_a", repo)

    got = _claim(conn, scope, repo, "src/app.py", "cs_a", ttl=30)
    assert got["ok"] is True
    before = _claim_rows(conn, scope, str(app))[0]
    assert float(before["expires_ts"]) - time.time() < 60

    assert _write(conn, "cs_a", app) is None
    rows = _claim_rows(conn, scope, str(app))
    assert len(rows) == 1, rows
    assert rows[0]["holder_session"] == "cs_a"
    assert int(rows[0]["lease_gen"]) == int(before["lease_gen"])
    assert float(rows[0]["expires_ts"]) > float(before["expires_ts"]) + 300

    # A second write keeps the same single lease (heartbeat, never a duplicate).
    assert _write(conn, "cs_a", app) is None
    assert len(_claim_rows(conn, scope, str(app))) == 1


def test_expired_lease_is_not_revived_by_heartbeat(env):
    """The heartbeat must never resurrect a lease the sweep already released."""
    base, conn, _db = env
    repo = base / "repo-hb"
    _repo(repo)
    scope = "sw-aba-5"
    _open_scope(conn, scope, repo)
    a_file = repo / "src" / "app.py"
    _lane(conn, scope, "cs_a", repo)

    assert _claim(conn, scope, repo, "src/app.py", "cs_a", ttl=600)["ok"] is True
    _expire(conn, scope, str(a_file))
    assert _claim_rows(conn, scope, str(a_file))[0]["holder_session"] == ""

    out = bus.claim_heartbeat(conn, scope, "cs_a", ttl=1800)
    assert out["ok"] is True
    assert out["renewed"] == []
    assert _claim_rows(conn, scope, str(a_file))[0]["holder_session"] == ""


def test_retry_after_solo_expiry_self_heals_by_reacquiring(env):
    """Expiry with nobody else touching the path is not stale: the caller re-acquires."""
    base, conn, _db = env
    repo = base / "repo-heal"
    _repo(repo)
    scope = "sw-aba-6"
    _open_scope(conn, scope, repo)
    app = repo / "src" / "app.py"
    _lane(conn, scope, "cs_a", repo)

    assert _claim(conn, scope, repo, "src/app.py", "cs_a", ttl=600)["ok"] is True
    _expire(conn, scope, str(app))

    assert _write(conn, "cs_a", app) is None
    rows = _claim_rows(conn, scope, str(app))
    assert rows and rows[0]["holder_session"] == "cs_a"
    assert float(rows[0]["expires_ts"]) > time.time()


# ── lanes that must stay unchanged ───────────────────────────────────────────

def test_worktree_isolated_lane_is_not_fenced(env):
    """A worktree lane owns its checkout: peer history on the project root cannot block it."""
    base, conn, _db = env
    repo = base / "repo-wt"
    base_sha = _init_git_repo(repo)
    scope = "sw-aba-7"
    _open_scope(conn, scope, repo, base_sha=base_sha)
    wt = loop_driver.provision_worker_worktree(repo, base, scope, "lane-wt", base_sha)
    assert wt["ok"] is True, wt
    wt_app = pathlib.Path(wt["worktree_path"]) / "src" / "app.py"
    _lane(conn, scope, "cs_w", repo, allowed=["src/**"], worktree_path=wt["worktree_path"])

    # Peer worked the same file in the project root, then released it.
    root_app = repo / "src" / "app.py"
    assert _claim(conn, scope, repo, "src/app.py", "cs_peer", ttl=600)["ok"] is True
    assert bus.claim_release(conn, scope, str(root_app), "cs_peer")["ok"] is True

    assert _write(conn, "cs_w", wt_app) is None


def test_step_prebound_claim_counts_as_ownership(env):
    """A lane claim still pre-bound under ``step:<id>`` is the caller's own lease."""
    base, conn, _db = env
    repo = base / "repo-step"
    _repo(repo)
    scope = "sw-aba-11"
    _open_scope(conn, scope, repo)
    app = repo / "src" / "app.py"
    step = _lane(conn, scope, "cs_a", repo)

    # Pre-bind the lane's claim under the step pre-holder (pre-transfer state).
    assert bus.claim_upsert(conn, scope, str(app), f"step:{step}", ttl=600)["ok"] is True
    assert _write(conn, "cs_a", app) is None
    assert _claim_rows(conn, scope, str(app))[0]["holder_session"] == f"step:{step}"


def test_read_only_lane_is_not_fenced(env):
    """Read-only lanes keep their existing capability refusal, never a claim-fence block."""
    base, conn, _db = env
    repo = base / "repo-ro"
    _repo(repo)
    scope = "sw-aba-8"
    _open_scope(conn, scope, repo)
    app = repo / "src" / "app.py"
    _lane(conn, scope, "cs_ro", repo, read_only=True)

    res = _write(conn, "cs_ro", app)
    assert isinstance(res, dict) and res.get("action") == "block", res
    text = json.dumps(res).lower()
    assert "claim_not_held" not in text and "stale_lease_gen" not in text, res


# ── primitives ───────────────────────────────────────────────────────────────

def test_claim_fence_check_typed_refusals_and_auto_acquire(env):
    base, conn, _db = env
    repo = base / "repo-unit"
    _repo(repo)
    scope = "sw-aba-9"
    _open_scope(conn, scope, repo)
    app = repo / "src" / "app.py"
    _lane(conn, scope, "cs_a", repo)
    started = time.time() - 30.0

    # Never held + peer record inside the attempt window -> claim_not_held.
    assert bus.claim_upsert(conn, scope, str(app), "cs_b", ttl=600)["ok"] is True
    assert bus.claim_release(conn, scope, str(app), "cs_b")["ok"] is True
    verdict = bus.claim_fence_check(conn, scope, "cs_a", [str(app)], attempt_ts=started, project_root=str(repo))
    assert verdict["ok"] is False
    assert verdict["error_code"] == "claim_not_held"
    assert verdict["failures"][0]["observed_lease_gen"] >= 1

    # Now the caller holds it -> no refusal.
    assert bus.claim_upsert(conn, scope, str(app), "cs_a", ttl=600)["ok"] is True
    assert bus.claim_fence_check(conn, scope, "cs_a", [str(app)], attempt_ts=started, project_root=str(repo))["ok"] is True

    # An unclaimed path with no history is acquired on the spot.
    fresh = repo / "src" / "fresh.py"
    verdict2 = bus.claim_fence_check(conn, scope, "cs_a", [str(fresh)], attempt_ts=started, project_root=str(repo))
    assert verdict2["ok"] is True and verdict2["acquired"]
    assert _claim_rows(conn, scope, str(fresh))

    # A live rival is a conflict, never a silent overwrite.
    rival_item = repo / "src" / "rival.py"
    assert bus.claim_upsert(conn, scope, str(rival_item), "cs_b", ttl=600)["ok"] is True
    verdict3 = bus.claim_fence_check(conn, scope, "cs_a", [str(rival_item)], attempt_ts=started, project_root=str(repo))
    assert verdict3["ok"] is False and verdict3["error_code"] == "claim_conflict"


def test_fence_skips_scratch_and_out_of_repo_targets(env):
    base, conn, _db = env
    repo = base / "repo-skip"
    _repo(repo)
    scope = "sw-aba-10"
    _open_scope(conn, scope, repo)
    scratch = base / "scratch" / "lane-a"
    scratch.mkdir(parents=True)
    inside = repo / "src" / "app.py"
    outside = base / "other" / "notes.txt"

    targets = pre_tool._shared_repo_claim_targets(
        [str(inside), str(scratch / "draft.txt"), str(outside), "src/app.py"],
        str(repo),
        [str(scratch)],
    )
    norm = {os.path.normpath(t).lower() for t in targets}
    assert os.path.normpath(str(inside)).lower() in norm
    assert os.path.normpath(str(scratch / "draft.txt")).lower() not in norm
    assert os.path.normpath(str(outside)).lower() not in norm
    # Relative in-repo targets resolve against the project root.
    assert any(t.endswith(os.path.join("src", "app.py")) for t in targets)
