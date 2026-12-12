"""v25 escape-latch acknowledgement: a latched lane is never laundered by a swarm call.

Regression cover for the ``project_root_escape`` self-clear bug:

* ``hive_*`` stays callable while a lane is latched (inbox/escalate), but no swarm call
  clears the latch — a read-only ``hive_inbox`` used to wipe it and let the next mutation
  snapshot the already-escaped project root.
* The only clear path is an explicit ``hive_scope(action='ack_root_changes', targets=[...])``
  by the swarm owner or @coordinator, and it clears exactly the named lane(s).

All fixtures are throwaway repos + real worktrees; no LLM calls.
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
pre_tool = load("_hooks.pre_tool")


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
    yield tmp_path, conn, db
    for sid in list(pre_tool.project_root_escape_latches()):
        pre_tool.acknowledge_root_escape([sid])
    bus.close_pooled(db)


def _open_scope(conn, scope_id: str, repo: pathlib.Path, base_sha: str, owner: str) -> None:
    bus.scope_open(
        conn,
        root_swarm_id=scope_id,
        owner_session=owner,
        vision_anchor="escape-latch ack",
        loop_spec={"project_root": str(repo), "base_sha": base_sha},
    )


def _lane(conn, scope_id: str, repo: pathlib.Path, bus_root: pathlib.Path, base_sha: str, lane: str, session: str,
          allowed: list[str] | None = None):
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


def _latch(session_id: str, repo: pathlib.Path, base_sha: str, path: str = "src/app.py") -> None:
    """Simulate the post-tool net's latch without re-running a real escape."""
    pre_tool._note_project_root_escape(
        session_id,
        {
            "project_root": str(repo),
            "head_before": base_sha,
            "head_after": base_sha,
            "head_changed": False,
            "paths": [path],
        },
    )


def _write(wtp: pathlib.Path, session_id: str, tool_call_id: str = "tc-w"):
    return init._on_pre_tool_call(
        tool_name="write_file",
        args={"path": str(wtp / "src" / "later.py"), "content": "LATER = 1\n"},
        session_id=session_id,
        tool_call_id=tool_call_id,
    )


# ── (a) a read-only hive_* call never clears the latch ───────────────────────

def test_inbox_while_latched_does_not_clear_and_mutation_still_blocks(env):
    base, conn, _db = env
    repo = base / "repo-ack-a"
    base_sha = _init_repo(repo)
    scope = "sw-ack-a"
    _open_scope(conn, scope, repo, base_sha, "owner_ack_a")
    _sid, wtp, _br = _lane(conn, scope, repo, base / "bus-ack-a", base_sha, "lane-w", "cs_ack_a")
    _latch("cs_ack_a", repo, base_sha)
    assert pre_tool._project_root_escape_for("cs_ack_a") is not None

    # A read-only swarm call stays allowed while latched ...
    assert init._on_pre_tool_call(
        tool_name="hive_inbox", args={}, session_id="cs_ack_a", tool_call_id="tc-inbox"
    ) is None
    # ... and must not launder the escape.
    assert pre_tool._project_root_escape_for("cs_ack_a") is not None, "hive_inbox cleared the latch"

    # Same for an escalation post: callable, but still latched.
    assert init._on_pre_tool_call(
        tool_name="hive_post",
        args={"to": "@coordinator", "message": "escalating my escape", "decision": True},
        session_id="cs_ack_a",
        tool_call_id="tc-post",
    ) is None
    assert pre_tool._project_root_escape_for("cs_ack_a") is not None, "hive_post cleared the latch"

    blocked = _write(wtp, "cs_ack_a")
    assert isinstance(blocked, dict) and blocked.get("action") == "block"
    text = json.dumps(blocked)
    assert "project_root_escape" in text
    # The exact recovery command is spelled out for the owner/@coordinator.
    assert "hive_scope(action='ack_root_changes', targets=['cs_ack_a'])" in text


def test_ack_command_in_message_is_the_one_that_works(env):
    """The command the block message names is exactly what the owner must run."""
    base, conn, _db = env
    repo = base / "repo-ack-a2"
    base_sha = _init_repo(repo)
    scope = "sw-ack-a2"
    _open_scope(conn, scope, repo, base_sha, "owner_ack_a2")
    _sid, wtp, _br = _lane(conn, scope, repo, base / "bus-ack-a2", base_sha, "lane-w", "cs_ack_a2")
    _latch("cs_ack_a2", repo, base_sha)

    msg = pre_tool._project_root_escape_message(
        (pre_tool._project_root_escape_for("cs_ack_a2") or {}).get("detail") or {}
    )
    assert "hive_scope(action='ack_root_changes', targets=['cs_ack_a2'])" in msg

    res = json.loads(
        tools.hive_scope(
            {"action": "ack_root_changes", "targets": ["cs_ack_a2"]}, session_id="owner_ack_a2"
        )
    )
    assert res.get("ok") is True, res
    assert pre_tool._project_root_escape_for("cs_ack_a2") is None
    assert _write(wtp, "cs_ack_a2") is None, "lane stayed blocked after the documented ack"


# ── (b) the ack clears exactly the named lane ────────────────────────────────

def test_owner_ack_clears_only_the_named_lane(env):
    base, conn, _db = env
    repo = base / "repo-ack-b"
    base_sha = _init_repo(repo)
    scope = "sw-ack-b"
    _open_scope(conn, scope, repo, base_sha, "owner_ack_b")
    bus_root = base / "bus-ack-b"
    _s1, wt_a, _b1 = _lane(conn, scope, repo, bus_root, base_sha, "lane-a", "cs_ack_ba")
    _s2, wt_b, _b2 = _lane(conn, scope, repo, bus_root, base_sha, "lane-b", "cs_ack_bb")
    _latch("cs_ack_ba", repo, base_sha)
    _latch("cs_ack_bb", repo, base_sha)

    res = json.loads(
        tools.hive_scope({"action": "ack_root_changes", "targets": ["lane-a"]}, session_id="owner_ack_b")
    )
    assert res.get("ok") is True, res
    assert res.get("action") == "ack_root_changes"
    assert res.get("count") == 1
    assert [c["lane"] for c in res.get("cleared") or []] == ["lane-a"]

    # Only the named lane is released.
    assert pre_tool._project_root_escape_for("cs_ack_ba") is None
    assert pre_tool._project_root_escape_for("cs_ack_bb") is not None, "ack leaked to another lane"
    assert _write(wt_a, "cs_ack_ba") is None
    still = _write(wt_b, "cs_ack_bb")
    assert isinstance(still, dict) and still.get("action") == "block"
    assert "project_root_escape" in json.dumps(still)

    # Every ack is audited on the hash-chained trail.
    rows = conn.execute(
        "SELECT actor_session, decision, event_type FROM audit_chain WHERE event_type='scope.ack_root_changes'"
    ).fetchall()
    assert any(str(r["actor_session"]) == "owner_ack_b" and str(r["decision"]) == "allow" for r in rows), rows

    # Re-acking a lane with no latch is honest about it (nothing to report as cleared).
    again = json.loads(
        tools.hive_scope({"action": "ack_root_changes", "targets": ["lane-a"]}, session_id="owner_ack_b")
    )
    assert again.get("ok") is True and again.get("count") == 0
    assert "lane-a" in (again.get("not_latched") or [])


def test_coordinator_ack_clears_the_named_lane(env):
    base, conn, _db = env
    repo = base / "repo-ack-b2"
    base_sha = _init_repo(repo)
    scope = "sw-ack-b2"
    _open_scope(conn, scope, repo, base_sha, "owner_ack_b2")
    _sid, wtp, _br = _lane(conn, scope, repo, base / "bus-ack-b2", base_sha, "lane-w", "cs_ack_b2w")
    bus.roster_upsert(
        conn, scope, "cs_ack_b2c", role_name="coord", role_profile="coordinator", state="active",
    )
    conn.commit()
    _latch("cs_ack_b2w", repo, base_sha)

    res = json.loads(
        tools.hive_scope({"action": "ack_root_changes", "targets": ["lane-w"]}, session_id="cs_ack_b2c")
    )
    assert res.get("ok") is True, res
    assert res.get("count") == 1
    assert pre_tool._project_root_escape_for("cs_ack_b2w") is None
    assert _write(wtp, "cs_ack_b2w") is None


def test_ack_rejects_a_target_outside_the_scope_roster(env):
    base, conn, _db = env
    repo = base / "repo-ack-b3"
    base_sha = _init_repo(repo)
    scope = "sw-ack-b3"
    _open_scope(conn, scope, repo, base_sha, "owner_ack_b3")
    _sid, _wtp, _br = _lane(conn, scope, repo, base / "bus-ack-b3", base_sha, "lane-w", "cs_ack_b3")

    res = json.loads(
        tools.hive_scope({"action": "ack_root_changes", "targets": ["ghost-lane"]}, session_id="owner_ack_b3")
    )
    assert res.get("ok") is False
    assert res.get("error_code") == "not_found"


# ── (c) a lane cannot acknowledge itself ─────────────────────────────────────

def test_worker_cannot_ack_itself_or_a_peer(env):
    base, conn, _db = env
    repo = base / "repo-ack-c"
    base_sha = _init_repo(repo)
    scope = "sw-ack-c"
    _open_scope(conn, scope, repo, base_sha, "owner_ack_c")
    bus_root = base / "bus-ack-c"
    _s1, wt_a, _b1 = _lane(conn, scope, repo, bus_root, base_sha, "lane-a", "cs_ack_ca")
    _s2, _wt_b, _b2 = _lane(conn, scope, repo, bus_root, base_sha, "lane-b", "cs_ack_cb")
    _latch("cs_ack_ca", repo, base_sha)
    _latch("cs_ack_cb", repo, base_sha)

    for targets in (["lane-a"], ["lane-b"], ["lane-a", "lane-b"]):
        res = json.loads(
            tools.hive_scope({"action": "ack_root_changes", "targets": targets}, session_id="cs_ack_ca")
        )
        assert res.get("ok") is False, res
        assert res.get("error_code") == "unauthorized"
        # Both latches survive every self/peer ack attempt.
        assert pre_tool._project_root_escape_for("cs_ack_ca") is not None
        assert pre_tool._project_root_escape_for("cs_ack_cb") is not None

    # The lane is still blocked after trying to clear itself.
    blocked = _write(wt_a, "cs_ack_ca")
    assert isinstance(blocked, dict) and blocked.get("action") == "block"
    assert "project_root_escape" in json.dumps(blocked)

    # Refusals are audited, so a self-ack attempt is visible on the trail.
    rows = conn.execute(
        "SELECT actor_session, decision FROM audit_chain WHERE event_type='scope.ack_root_changes'"
    ).fetchall()
    assert any(str(r["actor_session"]) == "cs_ack_ca" and str(r["decision"]) == "deny" for r in rows), rows
