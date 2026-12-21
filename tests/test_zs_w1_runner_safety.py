"""Wave ZS-W1 Lane W1-F: runner safety, exact verdict enums, unborn rollback & pause/wake SSOT."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from unittest.mock import patch

import bus
from _runner import outer_loop as ol
from _runner import wake_steer as ws
from _runner import worktrees_handback as wh


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        text=True,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        env={
            "PATH": subprocess.os.environ.get("PATH", ""),
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@example.com",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@example.com",
        },
        check=True,
    )


def test_sb01_compile_scope_digest_uses_exact_pass_enum(tmp_path: Path) -> None:
    conn = bus.connect(str(tmp_path / "swarm_bus.db"))
    try:
        sc = bus.scope_open(conn, root_swarm_id="root_sb01", owner_session="owner_1", scope_path=str(tmp_path))
        sid = sc["scope_id"]
        step_id = int(bus.step_create(conn, sid, "impl", role_profile="coder"))
        for name, verdict in (
            ("v1", "PASS"),
            ("v2", "NOT_PASSED"),
            ("v3", "BYPASS"),
            ("v4", "FAIL"),
            ("v5", "pass"),
        ):
            bus.artifact_add(
                conn,
                sid,
                "judge_1",
                name,
                type_value="verdict",
                body=f"verdict={verdict}",
                step_id=step_id,
                meta={"verdict": verdict},
            )
        steps = bus.step_list(conn, sid)
        digest = ol._compile_scope_digest(conn, sc, steps)
        # Only exact canonical PASS (case-insensitive trimmed: v1 and v5) may count -> 2/5.
        assert "2/5 passed." in digest
    finally:
        conn.close()


def test_sb01_verifier_fail_count_uses_exact_fail_enum(tmp_path: Path) -> None:
    conn = bus.connect(str(tmp_path / "swarm_bus.db"))
    try:
        sc = bus.scope_open(conn, root_swarm_id="root_sb01_fail", owner_session="owner_1", scope_path=str(tmp_path))
        sid = sc["scope_id"]
        step_id = int(bus.step_create(conn, sid, "impl", role_profile="coder"))
        for name, verdict, body in (
            ("f1", "FAIL", "tests broke"),
            ("f2", "NOT_FAIL", "all green"),
            ("f3", "PASS", "previously failed test now passes"),
            ("f4", "fail", "regression"),
            ("f5", "", "no failures detected"),
        ):
            bus.artifact_add(
                conn,
                sid,
                "judge_1",
                name,
                type_value="verdict",
                body=body,
                step_id=step_id,
                meta={"verdict": verdict},
            )
        assert ol._verifier_fail_count(conn, sid, step_id) == 2
    finally:
        conn.close()


def test_gba02_is_scope_stopped_by_user_distinguishes_system_pause() -> None:
    sys_pause = {
        "scope_id": "sc_sys",
        "state": "suspended",
        "loop_spec_json": json.dumps({"suspended": True, "user_stopped": False, "suspended_by": "system"}),
    }
    wd_pause = {
        "scope_id": "sc_wd",
        "state": "open",
        "loop_spec_json": json.dumps({"suspended": True, "user_stopped": False, "suspended_by": "watchdog"}),
    }
    user_pause = {
        "scope_id": "sc_user",
        "state": "suspended",
        "loop_spec_json": json.dumps({"suspended": True, "user_stopped": True, "suspended_by": "user"}),
    }
    with patch.object(ws._bus, "is_user_owned_pause", None, create=True):
        assert ws._is_scope_stopped_by_user("sc_sys", sys_pause) is False
        assert ws._is_scope_stopped_by_user("sc_wd", wd_pause) is False
        assert ws._is_scope_stopped_by_user("sc_user", user_pause) is True

    # When _bus.is_user_owned_pause is present, it is the sole authoritative SSOT.
    seen: list[dict] = []

    def _fake_ssot(sc: dict) -> bool:
        seen.append(sc)
        return sc.get("scope_id") == "sc_user"

    with patch.object(ws._bus, "is_user_owned_pause", _fake_ssot, create=True):
        assert ws._is_scope_stopped_by_user("sc_sys", sys_pause) is False
        assert ws._is_scope_stopped_by_user("sc_user", user_pause) is True
        assert len(seen) == 2


def test_gba09_ticketed_coord_wake_advances_dir_seq(tmp_path: Path) -> None:
    conn = bus.connect(str(tmp_path / "swarm_bus.db"))
    try:
        sc = bus.scope_open(conn, root_swarm_id="root_gba09", owner_session="owner_1", scope_path=str(tmp_path))
        sid = sc["scope_id"]
        bus.roster_upsert(conn, sid, "coord_1", role_name="coordinator", role_profile="coordinator", subagent_id="sa_c")
        m_ref = bus.post_msg(conn, sid, "owner_1", "primary", "steer", "@coordinator go", to_session="coord_1")
        tkt_id = int(m_ref)
        c_key = (sid, "coord_1")
        with ws._COORD_WAKE_LOCK:
            ws._RECENT_COORD_WAKES.pop(c_key, None)
        try:
            with patch.object(ws, "wake_teammate", return_value={"ok": True, "woke": True}):
                res1 = ws.notify_owner_or_wake(
                    conn, sid, sid, "coord_1", "go", ticket=tkt_id, audience="coordinator"
                )
            assert res1.get("ok") is True
            with ws._COORD_WAKE_LOCK:
                recorded = dict(ws._RECENT_COORD_WAKES.get(c_key) or {})
            assert int(recorded.get("dir_seq") or 0) >= tkt_id

            # Subsequent unticketed chatter wake for the same directive must be coalesced (not re-wake).
            res2 = ws.notify_owner_or_wake(
                conn, sid, sid, "coord_1", "chatter", ticket=0, audience="coordinator"
            )
            assert res2.get("coalesced") is True
            assert res2.get("woke") is False
        finally:
            with ws._COORD_WAKE_LOCK:
                ws._RECENT_COORD_WAKES.pop(c_key, None)
    finally:
        conn.close()


def test_gw02_integrate_fails_closed_on_ok_false_without_ran_flag(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    (repo / "base.txt").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "base.txt")
    _git(repo, "commit", "-m", "base")
    base_sha = _git(repo, "rev-parse", "HEAD").stdout.strip()

    bus_dir = tmp_path / "bus"
    bus_dir.mkdir()
    conn = bus.connect(str(bus_dir / "swarm_bus.db"))
    try:
        sc = bus.scope_open(conn, root_swarm_id="root_gw02", owner_session="owner_1", scope_path=str(repo))
        sid = sc["scope_id"]
        step_id = int(bus.step_create(conn, sid, "lane-1", role_profile="coder"))
        _git(repo, "checkout", "-b", "lane-1")
        (repo / "feature.txt").write_text("new\n", encoding="utf-8")
        _git(repo, "add", "feature.txt")
        _git(repo, "commit", "-m", "lane-1")
        _git(repo, "checkout", "main")
        import time as _t

        now_ts = _t.time()
        conn.execute(
            "INSERT INTO merge_queue(scope_id, step_id, branch_name, state, created_ts, updated_ts) VALUES(?, ?, 'lane-1', 'pending', ?, ?)",
            (sid, step_id, now_ts, now_ts),
        )
        conn.commit()

        # Return ok=False WITHOUT ran=True -> must still fail closed and never fast-forward project_root.
        with patch.object(wh, "verify_integrate_tree", return_value={"ok": False, "reason": "forced_fail"}):
            res = wh.integrate_scope_worktrees(conn, sid, bus_root=str(bus_dir), project_root=str(repo))
        assert res.get("applied") is False
        assert _git(repo, "rev-parse", "HEAD").stdout.strip() == base_sha
        assert not (repo / "feature.txt").exists()

        # Raising an exception inside verify_integrate_tree must also fail closed.
        with patch.object(wh, "verify_integrate_tree", side_effect=RuntimeError("boom")):
            res2 = wh.integrate_scope_worktrees(conn, sid, bus_root=str(bus_dir), project_root=str(repo))
        assert res2.get("applied") is False
        assert _git(repo, "rev-parse", "HEAD").stdout.strip() == base_sha
    finally:
        conn.close()


def test_gw07_unborn_head_rolls_back_ref_if_read_tree_raises(tmp_path: Path) -> None:
    repo = tmp_path / "unborn_repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    bus_dir = tmp_path / "bus"
    bus_dir.mkdir()
    conn = bus.connect(str(bus_dir / "swarm_bus.db"))
    try:
        sc = bus.scope_open(conn, root_swarm_id="root_gw07", owner_session="owner_1", scope_path=str(repo))
        sid = sc["scope_id"]
        step_id = int(bus.step_create(conn, sid, "lane-u", role_profile="coder"))
        wt_path = tmp_path / "wt_u"
        # Create an orphan commit on lane-u so main remains unborn
        _git(repo, "checkout", "--orphan", "lane-u")
        (repo / "init.txt").write_text("hello\n", encoding="utf-8")
        _git(repo, "add", "init.txt")
        _git(repo, "commit", "-m", "orphan init")
        _git(repo, "symbolic-ref", "HEAD", "refs/heads/main")
        _git(repo, "rm", "-rf", "--cached", ".")
        (repo / "init.txt").unlink()
        _git(repo, "branch", "swarm/root_gw07/integrate", "lane-u")
        import time as _t

        now_ts = _t.time()
        conn.execute(
            "INSERT INTO merge_queue(scope_id, step_id, branch_name, state, created_ts, updated_ts) VALUES(?, ?, 'lane-u', 'pending', ?, ?)",
            (sid, step_id, now_ts, now_ts),
        )
        conn.commit()
        assert wh._unborn_head(str(repo)) is True

        orig_run_git = wh._run_git

        def _fail_read_tree(cwd: str, args: list[str], *a, **kw):
            if args and args[0] == "read-tree":
                raise RuntimeError("read-tree exploded")
            return orig_run_git(cwd, args, *a, **kw)

        with (
            patch.object(wh, "verify_integrate_tree", return_value={"ran": True, "ok": True}),
            patch.object(wh, "_run_git", side_effect=_fail_read_tree),
        ):
            res = wh.integrate_scope_worktrees(conn, sid, bus_root=str(bus_dir), project_root=str(repo))
        assert res.get("applied") is False
        assert "read-tree exploded" in str(res.get("apply_error") or "")
        # Main branch ref must be rolled back to unborn state.
        assert wh._unborn_head(str(repo)) is True
        wt_path.mkdir(exist_ok=True)
    finally:
        conn.close()
