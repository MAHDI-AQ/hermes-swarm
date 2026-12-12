"""v25.1 Wave 1.2: live human co-editing via causal attribution and implicit human claims.

The GIT-02 post-tool net used to latch ``project_root_escape`` on *any* difference between two
whole-directory snapshots of ``project_root``. On a live repo that difference is usually the human:
they drop a screenshot, edit a README or reformat a file while the swarm works. These tests pin the
replacement behaviour:

* an unrelated file the human creates/edits mid-run never latches a lane; it becomes an implicit
  ``human:external`` claim (the cockpit's "edited by you"), and integration lands around it;
* a lane that really overwrites a git-tracked root file (or a file another holder leases), or moves
  root ``HEAD`` inside its own call, still latches ``project_root_escape``;
* integration fast-forwards/merges around human-dirty paths and escalates ``needs_you`` only on a
  true file overlap between the swarm delta and the human's uncommitted bytes.

Real throwaway git repos and real ``git worktree`` lanes: no LLM calls, no network, no install.
"""

from __future__ import annotations

import json
import os
import pathlib
import subprocess

import pytest

from _kit import load

bus = load("bus")
loop_driver = load("loop_driver")
init = load("__init__")
tools = load("tools")
root_latch = load("_guard.root_latch")
board_state = load("board_state")


# ── helpers ──────────────────────────────────────────────────────────────────

def _git(cwd: pathlib.Path | str, *args: str) -> subprocess.CompletedProcess[str]:
    cmd = ["git"]
    if os.name == "nt":
        cmd.extend(["-c", "core.longpaths=true"])
    cmd.extend(["-C", str(cwd), *args])
    return subprocess.run(cmd, capture_output=True, text=True, check=False)


def _init_repo(path: pathlib.Path) -> str:
    path.mkdir(parents=True, exist_ok=True)
    assert _git(path, "init").returncode == 0
    assert _git(path, "config", "user.email", "test@example.com").returncode == 0
    assert _git(path, "config", "user.name", "Test User").returncode == 0
    (path / "src").mkdir(exist_ok=True)
    (path / "src" / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    (path / "docs").mkdir(exist_ok=True)
    (path / "docs" / "readme.md").write_text("# docs\n", encoding="utf-8")
    (path / ".gitignore").write_text("dist/\ncoverage/\n", encoding="utf-8")
    assert _git(path, "add", ".").returncode == 0
    assert _git(path, "commit", "-m", "init").returncode == 0
    return _git(path, "rev-parse", "HEAD").stdout.strip()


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
    root_latch.reset()
    yield tmp_path, conn, db
    root_latch.reset()
    bus.close_pooled(db)


def _open_scope(conn, scope_id: str, repo: pathlib.Path, base_sha: str, owner: str) -> None:
    bus.scope_open(
        conn,
        root_swarm_id=scope_id,
        owner_session=owner,
        vision_anchor="human co-editing",
        loop_spec={"project_root": str(repo), "base_sha": base_sha},
    )


def _lane(
    conn,
    scope_id: str,
    repo: pathlib.Path,
    bus_root: pathlib.Path,
    base_sha: str,
    lane: str,
    session: str,
    *,
    allowed: list[str] | None = None,
):
    wt = loop_driver.provision_worker_worktree(repo, bus_root, scope_id, lane, base_sha)
    assert wt["ok"] is True, wt
    step_id = bus.step_create(
        conn,
        scope_id,
        lane,
        role_profile="coder",
        lane_key=lane,
        work_packet={
            "allowed_paths": allowed or ["src/**"],
            "project_root": str(repo),
            "worktree_path": wt["worktree_path"],
            "branch_name": wt["branch_name"],
            "base_sha": base_sha,
        },
    )
    bus.roster_upsert(
        conn,
        scope_id,
        session,
        role_name=lane,
        role_profile="coder",
        state="active",
        worktree_path=wt["worktree_path"],
        allowed_paths=allowed or ["src/**"],
    )
    conn.execute(
        "UPDATE steps SET status='active', child_session=? WHERE scope_id=? AND step_id=?",
        (session, scope_id, step_id),
    )
    conn.commit()
    return step_id, pathlib.Path(wt["worktree_path"]), wt["branch_name"]


def _arm_lane_write(wtp: pathlib.Path, session: str, tcid: str, rel: str = "src/feature.py") -> dict:
    """A sanctioned write inside the lane's own worktree, which arms the project-root net."""
    path = wtp / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("FEATURE = 1\n", encoding="utf-8")
    args = {"path": str(path), "content": "FEATURE = 1\n"}
    assert init._on_pre_tool_call(
        tool_name="write_file", args=args, session_id=session, tool_call_id=tcid
    ) is None
    return args


def _post_write(args: dict, session: str, tcid: str) -> None:
    init._on_post_tool_call(
        tool_name="write_file", args=args, result={"ok": True}, session_id=session, tool_call_id=tcid
    )


def _human_claims(conn, scope_id: str) -> dict[str, str]:
    return {
        str(r["item"]): str(r["holder_session"] or "")
        for r in bus.open_claims(conn, scope_id)
        if str(r["holder_session"] or "") == root_latch.HUMAN_HOLDER
    }


# ── 1. unrelated drop mid-run: no latch, implicit human claim, clean integrate ──

def test_human_dropped_file_mid_run_never_latches_and_integrates_cleanly(env):
    base, conn, _db = env
    repo = base / "repo-coedit"
    base_sha = _init_repo(repo)
    scope = "sw-coedit"
    _open_scope(conn, scope, repo, base_sha, "owner_coedit")
    step_id, wtp, branch = _lane(conn, scope, repo, base / "bus-coedit", base_sha, "lane-c", "cs_human")

    args = _arm_lane_write(wtp, "cs_human", "tc-drop")

    # While the lane's call is in flight the operator drops a screenshot and a note in the project
    # root -- the classic false-positive that used to latch the lane.
    (repo / "screenshot.png").write_bytes(b"\x89PNG\r\n\x1a\nhuman")
    (repo / "NOTES.md").write_text("# my notes\n", encoding="utf-8")

    _post_write(args, "cs_human", "tc-drop")
    assert init._project_root_escape_for("cs_human") is None, "an unrelated human drop latched the lane"

    claims = _human_claims(conn, scope)
    assert claims.get("screenshot.png") == root_latch.HUMAN_HOLDER, claims
    assert claims.get("NOTES.md") == root_latch.HUMAN_HOLDER, claims
    # The implicit claims are what the cockpit Claims slice renders for the operator.
    status = json.loads(tools.hive_scope({"action": "status", "scope_id": scope}, session_id="owner_coedit"))
    assert status.get("ok") is True, status
    assert {"screenshot.png", "NOTES.md"} <= {c["item"] for c in status.get("claims") or []}
    board = board_state.state_payload(conn, scope, viewer="owner_coedit", scope_id=scope)
    board_claims = [
        c for c in (board.get("claims") or [])
        if c.get("holder_session") == root_latch.HUMAN_HOLDER
    ]
    assert {"screenshot.png", "NOTES.md"} <= {c.get("item") for c in board_claims}, board_claims

    # ... and the lane still mutates freely: nothing was latched, so no wasted escalation turn.
    assert init._on_pre_tool_call(
        tool_name="write_file",
        args={"path": str(wtp / "src" / "later.py"), "content": "LATER = 1\n"},
        session_id="cs_human",
        tool_call_id="tc-later",
    ) is None

    enq = loop_driver.enqueue_and_rebase_worktree(
        conn, scope, step_id, "lane-c", branch, str(wtp), str(repo), str(base / "bus-coedit"), base_sha
    )
    assert enq["state"] == "merged", enq
    res = loop_driver.integrate_scope_worktrees(
        conn, scope, bus_root=str(base / "bus-coedit"), project_root=str(repo)
    )
    assert res["ok"] is True, res
    assert res["applied"] is True and res["apply_method"] == "ff-only"
    assert (repo / "src" / "feature.py").read_text(encoding="utf-8") == "FEATURE = 1\n"
    # Human work is preserved byte for byte and reported, not rejected as a repo-wide conflict.
    assert (repo / "screenshot.png").read_bytes() == b"\x89PNG\r\n\x1a\nhuman"
    assert (repo / "NOTES.md").read_text(encoding="utf-8") == "# my notes\n"
    assert {"NOTES.md", "screenshot.png"} <= set(res.get("human_edit_paths") or [])
    assert res.get("human_overlap") == []


# ── 2. a tracked file already dirty before the run is the human's, not the lane's ──

def test_pre_existing_human_dirty_file_is_not_an_escape(env):
    base, conn, _db = env
    repo = base / "repo-dirty"
    base_sha = _init_repo(repo)
    scope = "sw-dirty"
    _open_scope(conn, scope, repo, base_sha, "owner_dirty")
    _step_id, wtp, _branch = _lane(conn, scope, repo, base / "bus-dirty", base_sha, "lane-d", "cs_dirty")

    docs = repo / "docs" / "readme.md"
    docs.write_text("# human draft\n", encoding="utf-8")

    args = _arm_lane_write(wtp, "cs_dirty", "tc-dirty")
    docs.write_text("# human draft v2\n", encoding="utf-8")
    _post_write(args, "cs_dirty", "tc-dirty")

    assert init._project_root_escape_for("cs_dirty") is None, "editing a file that was already dirty latched"
    assert _human_claims(conn, scope).get("docs/readme.md") == root_latch.HUMAN_HOLDER
    assert docs.read_text(encoding="utf-8") == "# human draft v2\n"


# ── 3. a real lane overwrite still latches ──────────────────────────────────

def test_lane_overwrite_of_tracked_root_file_still_latches(env):
    base, conn, _db = env
    repo = base / "repo-lane-esc"
    base_sha = _init_repo(repo)
    scope = "sw-lane-esc"
    _open_scope(conn, scope, repo, base_sha, "owner_lane_esc")
    _step_id, wtp, _branch = _lane(conn, scope, repo, base / "bus-lane-esc", base_sha, "lane-e", "cs_lane_esc")

    args = _arm_lane_write(wtp, "cs_lane_esc", "tc-esc")
    # The lane's call overwrote a git-tracked root file outside its clamp (a route the static guard
    # cannot see: an alias, a script it wrote, `python -c`).
    (repo / "src" / "app.py").write_text("VALUE = 'escaped'\n", encoding="utf-8")
    _post_write(args, "cs_lane_esc", "tc-esc")

    latch = init._project_root_escape_for("cs_lane_esc")
    assert latch is not None, "a tracked overwrite no longer latches"
    detail = latch["detail"]
    assert detail["head_changed"] is False
    assert "src/app.py" in detail["paths"]
    assert detail["attribution"]["src/app.py"]["kind"] == "offense"
    assert detail["attribution"]["src/app.py"]["reason"] == "overwrote a git-tracked file outside the clamp"
    # A real escape is not laundered into a cosy human claim.
    assert "src/app.py" not in _human_claims(conn, scope)

    blocked = init._on_pre_tool_call(
        tool_name="write_file",
        args={"path": str(wtp / "src" / "later.py"), "content": "LATER = 1\n"},
        session_id="cs_lane_esc",
        tool_call_id="tc-later",
    )
    assert isinstance(blocked, dict) and blocked.get("action") == "block"
    assert "project_root_escape" in json.dumps(blocked)


# ── 4. a path leased by another swarm holder is still an escape ─────────────

def test_lane_overwrite_of_another_holders_lease_still_latches(env):
    base, conn, _db = env
    repo = base / "repo-lease"
    base_sha = _init_repo(repo)
    scope = "sw-lease"
    _open_scope(conn, scope, repo, base_sha, "owner_lease")
    _step_id, wtp, _branch = _lane(conn, scope, repo, base / "bus-lease", base_sha, "lane-l", "cs_lease")
    # Another lane leased an untracked report path: untracked alone would read as "human".
    assert bus.claim_upsert(conn, scope, "reports/audit.md", "cs_other_lane").get("ok") is True

    args = _arm_lane_write(wtp, "cs_lease", "tc-lease")
    (repo / "reports").mkdir(exist_ok=True)
    (repo / "reports" / "audit.md").write_text("clobbered\n", encoding="utf-8")
    _post_write(args, "cs_lease", "tc-lease")

    latch = init._project_root_escape_for("cs_lease")
    assert latch is not None, "overwriting another holder's lease was not attributed"
    assert "reports/audit.md" in latch["detail"]["paths"]
    assert "leased by another swarm holder" in latch["detail"]["attribution"]["reports/audit.md"]["reason"]


# ── 5. integration: fast-forward around human edits, needs_you only on overlap ──

def _lane_delta(env, repo: pathlib.Path, scope: str, content: str):
    """A committed lane delta on ``src/app.py`` already merged into the integrate branch."""
    conn = env[1]
    base_sha = _init_repo(repo)
    _open_scope(conn, scope, repo, base_sha, f"owner_{scope}")
    bus_root = repo.parent / f"bus-{scope}"
    step_id, wtp, branch = _lane(conn, scope, repo, bus_root, base_sha, "lane-x", f"cs_{scope}")
    (wtp / "src" / "app.py").write_text(content, encoding="utf-8")
    enq = loop_driver.enqueue_and_rebase_worktree(
        conn, scope, step_id, "lane-x", branch, str(wtp), str(repo), str(bus_root), base_sha
    )
    assert enq["state"] == "merged", enq
    return conn, bus_root


def test_integration_lands_around_unrelated_human_edit(env):
    base, _conn, _db = env
    repo = base / "repo-around"
    conn, bus_root = _lane_delta(env, repo, "sw-around", "VALUE = 'lane'\n")

    # The human edits a *different* file in the project root and leaves it uncommitted.
    (repo / "docs" / "readme.md").write_text("# edited by me\n", encoding="utf-8")

    res = loop_driver.integrate_scope_worktrees(conn, "sw-around", bus_root=str(bus_root), project_root=str(repo))
    assert res["ok"] is True, res
    assert res["applied"] is True
    assert res["human_overlap"] == []
    assert (repo / "src" / "app.py").read_text(encoding="utf-8") == "VALUE = 'lane'\n"
    assert (repo / "docs" / "readme.md").read_text(encoding="utf-8") == "# edited by me\n"
    needs = conn.execute(
        "SELECT COUNT(*) FROM messages WHERE scope_id='sw-around' AND kind='need_decision'"
    ).fetchone()[0]
    assert int(needs) == 0, "an unrelated human edit asked the operator for a decision"


def test_integration_escalates_needs_you_on_true_file_overlap(env):
    base, _conn, _db = env
    repo = base / "repo-overlap"
    conn, bus_root = _lane_delta(env, repo, "sw-overlap", "VALUE = 'lane'\n")

    # Same file, different bytes, uncommitted: a true overlap neither side can land alone.
    (repo / "src" / "app.py").write_text("VALUE = 'human'\n", encoding="utf-8")

    res = loop_driver.integrate_scope_worktrees(conn, "sw-overlap", bus_root=str(bus_root), project_root=str(repo))
    assert res["ok"] is False
    assert res["applied"] is False
    assert res["apply_error"] == "dirty_project_root_conflict"
    assert "src/app.py" in (res.get("conflict_files") or [])
    assert res["human_overlap"] == ["src/app.py"]
    overlap_conflict = [c for c in res["conflicts"] if c.get("human_overlap")]
    assert overlap_conflict and overlap_conflict[0]["edited_by"] == root_latch.HUMAN_HOLDER
    # Nothing was clobbered, staged or committed on the human's behalf.
    assert (repo / "src" / "app.py").read_text(encoding="utf-8") == "VALUE = 'human'\n"

    row = conn.execute(
        "SELECT body FROM messages WHERE scope_id='sw-overlap' AND kind='need_decision' "
        "AND pinned=1 ORDER BY id DESC LIMIT 1"
    ).fetchone()
    assert row is not None, "a true overlap must escalate to needs_you"
    body = str(row["body"])
    assert "human_edit_overlap" in body and "src/app.py" in body

    # Retrying does not flood the board with duplicate escalations.
    loop_driver.integrate_scope_worktrees(conn, "sw-overlap", bus_root=str(bus_root), project_root=str(repo))
    count = conn.execute(
        "SELECT COUNT(*) FROM messages WHERE scope_id='sw-overlap' AND kind='need_decision'"
    ).fetchone()[0]
    assert int(count) == 1, count


# ── 6. unit cover for the attribution primitives ────────────────────────────

def test_classify_root_delta_tracks_path_inode_mtime_size_sha(tmp_path):
    repo = tmp_path / "repo-sig"
    _init_repo(repo)
    before = {"ok": True, "head": "abc", "paths": {}}
    notes = repo / "NOTES.md"
    notes.write_bytes(b"# notes\n")
    after = {"ok": True, "head": "abc", "paths": {"NOTES.md": f"{notes.stat().st_mtime_ns}:{notes.stat().st_size}"}}

    decision = root_latch.classify_root_delta(root=str(repo), before=before, after=after)
    assert decision["human"] == ["NOTES.md"]
    assert decision["offenders"] == []
    sig = decision["signatures"]["NOTES.md"]
    assert set(sig) >= {"inode", "mtime_ns", "size", "sha256"}
    assert sig["size"] == 8
    assert len(sig["sha256"]) == 64
    # ... and the signature is remembered across calls for the same path.
    assert root_latch.signatures_for(str(repo))["NOTES.md"]["sha256"] == sig["sha256"]


def test_classify_dirty_paths_marks_unclaimed_dirty_as_human(env):
    _base, conn, _db = env
    repo = _base / "repo-dirtypaths"
    base_sha = _init_repo(repo)
    scope = "sw-dirtypaths"
    _open_scope(conn, scope, repo, base_sha, "owner_dp")
    conn.execute("DELETE FROM claims WHERE scope_id=?", (scope,))
    conn.commit()

    out = root_latch.classify_dirty_paths(conn, scope, {"shot.png", "src/app.py"}, project_root=str(repo))
    assert out["human"] == [] and out["swarm"] == []
    assert out["unknown"] == ["shot.png", "src/app.py"]

    bus.claim_upsert(conn, scope, "shot.png", root_latch.HUMAN_HOLDER, project_root=str(repo))
    bus.claim_upsert(conn, scope, "src/app.py", "cs_owner_lane", project_root=str(repo))
    out2 = root_latch.classify_dirty_paths(conn, scope, {"shot.png", "src/app.py"}, project_root=str(repo))
    assert out2["human"] == ["shot.png"]
    assert out2["swarm"] == ["src/app.py"]
    assert out2["unknown"] == []


def test_path_is_covered_matches_prefixes_and_globs():
    assert root_latch.path_is_covered("src/app.py", ["src/**"]) is True
    assert root_latch.path_is_covered("src/deep/app.py", ["src"]) is True
    assert root_latch.path_is_covered("./src/app.py", ["src/app.py"]) is True
    assert root_latch.path_is_covered("docs/a.md", ["src/**"]) is False
    assert root_latch.path_is_covered("NOTES.md", ["src"]) is False
