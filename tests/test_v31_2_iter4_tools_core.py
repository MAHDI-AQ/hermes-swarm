"""Iteration 4B Lane C (tools-core) regression tests.

Covers CHAOS-01..05, CHAOS-09..11, MF-02/04/05/08, GIT-06/07/08, and OS-03/04
hermetically with ``tmp_path`` and synthetic fixtures only.
"""
from __future__ import annotations

import ast
import json
import os
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from _kit import load

bus = load("bus")
tools = load("tools")
common = load("_tools.common")
scope_mod = load("_tools.scope")
scope_lc = load("_tools.scope_lifecycle")
conf_roots = load("_tools.confinement_roots")
commands = load("commands")
init = load("__init__")

REPO_ROOT = Path(__file__).resolve().parents[1]


def _strict_loads(raw: str) -> dict:
    def _reject(tok: str) -> None:
        raise AssertionError(f"non-strict JSON constant emitted: {tok}")

    return json.loads(raw, parse_constant=_reject)


def _git_cmd(repo: Path, *args: str, input_bytes: bytes | None = None) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env.update(
        {
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_PAGER": "cat",
            "GIT_AUTHOR_NAME": "Test Bot",
            "GIT_AUTHOR_EMAIL": "bot@example.com",
            "GIT_COMMITTER_NAME": "Test Bot",
            "GIT_COMMITTER_EMAIL": "bot@example.com",
        }
    )
    return subprocess.run(
        ["git", "-c", "user.name=Test Bot", "-c", "user.email=bot@example.com", *args],
        cwd=str(repo),
        input=input_bytes,
        capture_output=True,
        check=False,
        env=env,
    )


def _init_git_repo(repo: Path) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    assert _git_cmd(repo, "init").returncode == 0
    (repo / "README.md").write_text("base\n", encoding="utf-8")
    assert _git_cmd(repo, "add", "README.md").returncode == 0
    assert _git_cmd(repo, "commit", "-m", "init").returncode == 0
    res = _git_cmd(repo, "rev-parse", "HEAD")
    assert res.returncode == 0
    return res.stdout.decode("utf-8").strip()


@pytest.fixture()
def swarm_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    home = tmp_path / "hermes_home"
    home.mkdir(parents=True, exist_ok=True)
    project = tmp_path / "project"
    project.mkdir(parents=True, exist_ok=True)
    db = home / "plugin-data" / "swarm-bus" / "swarm_bus.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_SWARM_DB_PATH", str(db))
    monkeypatch.setenv("SWARM_WORKSPACE_ROOT", str(project))
    monkeypatch.delenv("HERMES_SWARM_OPT_IN", raising=False)
    monkeypatch.setattr(tools, "_db_path", lambda: str(db))
    conn = bus.connect(str(db))
    yield {"home": home, "project": project, "db": db, "conn": conn}
    conn.close()
    bus.close_pooled(str(db))
    init._PLUGIN_CTX = None


# ── CHAOS-01: linear code-fence stripper (no ReDoS) ──────────────────────────


def test_chaos01_strip_code_fence_linear_and_correct():
    assert common._loads_lenient('```json\n{"a": 1}\n```') == {"a": 1}
    assert common._loads_lenient("```python\n[1, 2, 3]\n```") == [1, 2, 3]
    assert common._loads_lenient("```\n[4, 5]\n```") == [4, 5]
    truncated = "```json\n" + (" " * 20_000) + ("x" * 20_000)
    t0 = time.monotonic()
    assert common._loads_lenient(truncated) is None
    assert (time.monotonic() - t0) < 0.2


# ── CHAOS-02: safe pre-try coercions in hive_scope & hive_spawn ──────────────


def test_chaos02_pre_try_coercions_return_json_errors(swarm_env):
    invalid_cases = [
        ({"action": ["bad"]}, "s1"),
        ({"action": "open", "parent_scope_id": {"bad": 1}}, "s1"),
        ({"action": "capabilities", "intent": ["bad"]}, "s1"),
        ({"action": "inspect_archive", "scope_id": ["bad"]}, "s1"),
    ]
    for args, sid in invalid_cases:
        res = _strict_loads(tools.hive_scope(args, session_id=sid))
        assert res["ok"] is False
        assert res["error_code"] == "invalid_param"

    # Non-finite limits are clamped safely (no uncaught OverflowError/ValueError).
    cap_inf = _strict_loads(tools.hive_scope({"action": "capabilities", "limit": float("inf")}, session_id="s1"))
    assert cap_inf["ok"] is True
    hist_nan = _strict_loads(tools.hive_scope({"action": "history", "limit": float("nan")}, session_id="s1"))
    assert isinstance(hist_nan.get("ok"), bool)

    sp_bad = _strict_loads(tools.hive_spawn({"role": ["coder"], "brief": "go"}, session_id="s1"))
    assert sp_bad["ok"] is False
    assert sp_bad["error_code"] == "invalid_param"

    sp_batch = _strict_loads(
        tools.hive_spawn({"workers": [{"role": ["coder"], "brief": "go"}]}, session_id="s1")
    )
    assert sp_batch["ok"] is False or any(e.get("error_code") == "invalid_param" for e in (sp_batch.get("errors") or []))


# ── CHAOS-03: reject malformed/deep launch steps before creating scope ───────


def test_chaos03_launch_rejects_malformed_and_deep_steps(swarm_env):
    conn = swarm_env["conn"]
    proj = str(swarm_env["project"])

    # Invalid dict (wrapped to [{"bad": 1}] by loose_in_v2) must fail cleanly with 0 scopes.
    r_bad = _strict_loads(
        tools.hive_scope(
            {"action": "launch", "goal": "test", "project_root": proj, "steps": {"bad": 1}, "wait": False},
            session_id="owner_c03",
        )
    )
    assert r_bad["ok"] is False
    assert r_bad["error_code"] == "invalid_param"
    assert conn.execute("SELECT COUNT(*) FROM scopes").fetchone()[0] == 0

    # Deeply nested steps must return quickly without hanging or opening a scope.
    deep: dict = {"role": "coder", "objective": "nested"}
    cur = deep
    for _ in range(40):
        nxt: dict = {}
        cur["child"] = nxt
        cur = nxt
    t0 = time.monotonic()
    r_deep = _strict_loads(
        tools.hive_scope(
            {"action": "launch", "goal": "test", "project_root": proj, "steps": [deep], "wait": True},
            session_id="owner_c03",
        )
    )
    assert (time.monotonic() - t0) < 1.0
    assert r_deep["ok"] is False
    assert r_deep["error_code"] == "invalid_param"
    assert conn.execute("SELECT COUNT(*) FROM scopes").fetchone()[0] == 0

    # CHAOS-11: infinite timeout_s clamps to 0.0 (never emits Infinity).
    wait_flag, timeout_s, _detach = scope_mod._parse_sync_wait_args({"timeout_s": float("inf"), "wait": False}, default_wait=True)
    assert wait_flag is False
    assert timeout_s == 0.0


# ── CHAOS-04 & CHAOS-11: finite int / bool / strict RFC 8259 JSON ────────────


def test_chaos04_and_11_numeric_and_json_hygiene():
    assert common._int(float("nan"), 5) == 5
    assert common._int(float("inf"), 5) == 5
    assert common._int(float("-inf"), 5) == 5
    assert common._int("inf", 7) == 7
    assert common._int("nan", 7) == 7
    with pytest.raises(ValueError, match="finite integer"):
        common._int(float("inf"), 0, strict=True, field="limit")
    with pytest.raises(ValueError, match="finite integer"):
        common._int(float("nan"), 0, strict=True, field="limit")

    assert common._parse_bool(float("nan"), default=False) is False
    assert common._parse_bool(float("inf"), default=None) is None

    ok_raw = common._ok(x=float("nan"), y=float("inf"), nested=[float("-inf"), 1.5])
    parsed_ok = _strict_loads(ok_raw)
    assert parsed_ok["x"] is None and parsed_ok["y"] is None and parsed_ok["nested"] == [None, 1.5]

    fail_raw = common._fail("bad", x=float("nan"))
    parsed_fail = _strict_loads(fail_raw)
    assert parsed_fail["ok"] is False and parsed_fail["x"] is None


# ── CHAOS-05: bounded echoes on hive_memory & hive_artifact(slice) ───────────


def test_chaos05_bounded_memory_and_artifact_echoes(swarm_env):
    conn = swarm_env["conn"]
    sid = "sw-c05"
    bus.scope_open(conn, root_swarm_id=sid, vision_anchor="echo cap test", owner_session="owner_c05", loop_spec={"project_root": str(swarm_env["project"])})
    conn.commit()

    big_val = "X" * 300_000
    put_raw = tools.hive_memory({"action": "put", "scope_id": sid, "key": "kbig", "value": big_val}, session_id="owner_c05")
    assert len(put_raw) < 4_000
    put_res = _strict_loads(put_raw)
    assert put_res["ok"] is True
    assert put_res["truncated"] is True
    assert put_res["value_bytes"] == 300_000

    q_raw = tools.hive_memory({"action": "query", "scope_id": sid, "query": "kbig"}, session_id="owner_c05")
    assert len(q_raw) < 12_000
    q_res = _strict_loads(q_raw)
    assert q_res["ok"] is True
    assert q_res["truncated"] is True
    assert q_res["facts"][0]["fact_id"] == put_res["fact_id"]

    huge_line = "Y" * 260_000
    art = bus.artifact_add(conn, sid, "owner_c05", "big.txt", type_value="evidence", body=huge_line, mime_type="text/plain")
    conn.commit()
    sl_raw = tools.hive_artifact(
        {"action": "slice", "scope_id": sid, "artifact_id": art["id"], "start_line": 1, "end_line": 5},
        session_id="owner_c05",
    )
    assert len(sl_raw) < 20_000
    sl_res = _strict_loads(sl_raw)
    assert sl_res["ok"] is True
    assert sl_res["truncated"] is True
    assert sl_res["char_truncated"] is True


# ── CHAOS-09: reparent requires explicit depends_on ──────────────────────────


def test_chaos09_reparent_requires_depends_on_key(swarm_env):
    conn = swarm_env["conn"]
    sid = "sw-c09"
    bus.scope_open(conn, root_swarm_id=sid, vision_anchor="dag test", owner_session="owner_c09", loop_spec={"project_root": str(swarm_env["project"])})
    s1 = bus.step_create(conn, sid, "s1", role_profile="coder", lane_key="s1")
    s2 = bus.step_create(conn, sid, "s2", role_profile="coder", lane_key="s2", depends_on=[s1])
    conn.commit()

    bad = _strict_loads(
        tools.hive_task({"action": "reparent", "scope_id": sid, "step_id": s2, "parent_id": s1}, session_id="owner_c09")
    )
    assert bad["ok"] is False
    assert bad["error_code"] == "missing_param"
    row_after = conn.execute("SELECT depends_on_json FROM steps WHERE scope_id=? AND step_id=?", (sid, s2)).fetchone()
    assert json.loads(row_after[0]) == [s1]

    # Explicit depends_on=[] clears intentionally.
    cleared = _strict_loads(
        tools.hive_task({"action": "reparent", "scope_id": sid, "step_id": s2, "depends_on": []}, session_id="owner_c09")
    )
    assert cleared["ok"] is True
    assert cleared["depends_on"] == []


# ── CHAOS-10: reject whitespace-only summary & dedup repeat done submits ─────


def test_chaos10_submit_rejects_blank_summary_and_dedups_done(swarm_env):
    conn = swarm_env["conn"]
    sid = "sw-c10"
    bus.scope_open(conn, root_swarm_id=sid, vision_anchor="submit test", owner_session="owner_c10", loop_spec={"project_root": str(swarm_env["project"])})
    bus.roster_upsert(conn, sid, "sess_w1", role_name="coder", role_profile="coder", parent_session="owner_c10")
    st = bus.step_create(conn, sid, "w1", role_profile="coder", lane_key="w1")
    conn.execute("UPDATE steps SET child_session='sess_w1', status='active' WHERE scope_id=? AND step_id=?", (sid, st))
    conn.commit()

    blank = _strict_loads(
        tools.hive_submit({"scope_id": sid, "step_id": st, "outcome": "done", "summary": "   "}, session_id="sess_w1")
    )
    assert blank["ok"] is False
    assert blank["error_code"] == "missing_param"

    first = _strict_loads(
        tools.hive_submit(
            {"scope_id": sid, "step_id": st, "outcome": "done", "summary": "Implemented widget in widget.py"},
            session_id="sess_w1",
        )
    )
    assert first["ok"] is True

    # Exact replay deduplicates without appending a new board row; distinct follow-up appends (LIFE-05 / A-03).
    before_msgs = conn.execute("SELECT COUNT(*) FROM messages WHERE scope_id=?", (sid,)).fetchone()[0]
    replay = _strict_loads(
        tools.hive_submit(
            {"scope_id": sid, "step_id": st, "outcome": "done", "summary": "Implemented widget in widget.py"},
            session_id="sess_w1",
        )
    )
    after_replay = conn.execute("SELECT COUNT(*) FROM messages WHERE scope_id=?", (sid,)).fetchone()[0]
    assert replay["ok"] is True and replay.get("deduplicated") is True and after_replay == before_msgs

    followup = _strict_loads(
        tools.hive_submit(
            {"scope_id": sid, "step_id": st, "outcome": "done", "summary": "Widget finished again"},
            session_id="sess_w1",
        )
    )
    after_followup = conn.execute("SELECT COUNT(*) FROM messages WHERE scope_id=?", (sid,)).fetchone()[0]
    assert followup["ok"] is True and not followup.get("idempotent_replay") and after_followup == before_msgs + 1


# ── MF-02: hive_review(vote) accepts string and list evidence ────────────────


def test_mf02_hive_review_vote_handles_evidence_string_and_list(swarm_env):
    conn = swarm_env["conn"]
    sid = "sw-mf02"
    bus.scope_open(conn, root_swarm_id=sid, vision_anchor="review test", owner_session="owner_mf02", loop_spec={"project_root": str(swarm_env["project"])})
    bus.roster_upsert(conn, sid, "auth_s", role_name="coder", role_profile="coder", parent_session="owner_mf02")
    bus.roster_upsert(conn, sid, "rev_s", role_name="verifier", role_profile="verifier", parent_session="owner_mf02")
    bus.roster_upsert(conn, sid, "rev_b", role_name="auditor", role_profile="auditor", parent_session="owner_mf02")
    conn.commit()

    opened = _strict_loads(
        tools.hive_review(
            {
                "action": "open",
                "scope_id": sid,
                "artifact_ref": "src/a.py",
                "reviewers": ["@verifier", "@auditor"],
                "quorum_mode": "majority",
                "blind": True,
                "blind_round": True,
                "max_rounds": 2,
            },
            session_id="auth_s",
        )
    )
    assert opened["ok"] is True, opened
    rid = opened["review_id"]
    _strict_loads(tools.hive_review({"action": "vote", "scope_id": sid, "review_id": rid, "decision": "request_changes", "body": "fix"}, session_id="rev_s"))
    _strict_loads(tools.hive_review({"action": "resolve", "scope_id": sid, "review_id": rid, "body": "fixed"}, session_id="auth_s"))
    flip_str = _strict_loads(
        tools.hive_review(
            {
                "action": "vote",
                "scope_id": sid,
                "review_id": rid,
                "decision": "approve",
                "body": "verified",
                "falsifier": "edge case guarded",
                "evidence": "pytest -q -> 12 passed",
            },
            session_id="rev_s",
        )
    )
    assert flip_str["ok"] is True, flip_str
    assert flip_str["tool_output"] == "pytest -q -> 12 passed"

    flip_list = _strict_loads(
        tools.hive_review(
            {
                "action": "vote",
                "scope_id": sid,
                "review_id": rid,
                "decision": "approve",
                "body": "verified list",
                "falsifier": "both lines checked",
                "evidence": ["line1 ok", "line2 ok"],
            },
            session_id="rev_b",
        )
    )
    assert flip_list["ok"] is True, flip_list
    assert flip_list["tool_output"] == "line1 ok\nline2 ok"


# ── MF-04: forced close preserves integration_failed from merge_queue ────────


def test_mf04_forced_close_preserves_integration_failed_from_merge_queue(swarm_env):
    conn = swarm_env["conn"]
    sid = "sw-mf04"
    bus.scope_open(conn, root_swarm_id=sid, vision_anchor="conflict close", owner_session="owner_mf04", loop_spec={"project_root": str(swarm_env["project"])})
    st = bus.step_create(conn, sid, "lane-a", role_profile="coder", lane_key="lane-a")
    conn.execute("UPDATE steps SET status='skipped' WHERE scope_id=? AND step_id=?", (sid, st))
    bus.merge_queue_enqueue(conn, sid, st, "lane-a", "swarm/lane-a", state="conflict", conflict_files=["src/app.py"])
    conn.commit()

    forced = _strict_loads(
        tools.hive_scope({"action": "close", "scope_id": sid, "force": True, "summary": "force"}, session_id="owner_mf04")
    )
    assert forced["ok"] is True
    assert forced["closed"] is True
    assert forced["verified"] is False
    assert forced["integration_failed"] is True
    assert "src/app.py" in (forced.get("conflict_files") or [])


# ── MF-05: unregister_scope_dev_server_pid cleans tracked PIDs on reap ───────


def test_mf05_reap_scope_dev_servers_unregisters_tracked_pids(monkeypatch: pytest.MonkeyPatch):
    sc = "sw-mf05"
    common._SCOPE_DEV_SERVER_PIDS.pop(sc, None)
    common.register_scope_dev_server_pid(sc, 987654)
    assert 987654 in common._SCOPE_DEV_SERVER_PIDS.get(sc, set())
    monkeypatch.setattr(common, "_dev_server_kill_one", lambda pid, grace_s=0.0: {"ok": True, "pid": pid})
    res = common.reap_scope_dev_servers(sc, grace_s=0.0)
    assert res["ok"] is True
    assert 987654 in res["pids"]
    assert sc not in common._SCOPE_DEV_SERVER_PIDS


# ── MF-08: /swarm init honestly reports destination path ─────────────────────


def test_mf08_init_reports_actual_project_yaml_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    home = tmp_path / "hermes_home"
    proj = tmp_path / "proj"
    home.mkdir()
    proj.mkdir()
    (proj / ".git").mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.delenv("HERMES_SWARM_PROJECT_STORAGE", raising=False)

    class _Ctx:
        def __init__(self) -> None:
            self.answers = ["room"]

        def session_cwd(self) -> str:
            return str(proj)

        def ask_choice(self, _q: str, _c: list):
            return self.answers.pop(0) if self.answers else None

    out = commands._init_text(_Ctx(), "sess-mf08", "")
    assert "mode        room" in out
    if (proj / ".swarm" / "project.yaml").is_file():
        assert "saved to .swarm/project.yaml" in out
        cfg_file = proj / ".swarm" / "project.yaml"
    else:
        assert "saved to .swarm/project.yaml" not in out
        assert "project.yaml" in out
        import _spaces.cascade as _csc

        sdir = _csc.resolve_swarm_dir(proj)
        assert sdir is not None
        cfg_file = sdir / "project.yaml"
    assert cfg_file.is_file() and "interaction_mode: room" in cfg_file.read_text(encoding="utf-8")


# ── GIT-06 / GIT-07 / GIT-08: binary/CRLF/Arabic undo, rename, staged, env ───


def test_git06_07_08_undo_and_dirty_and_env(swarm_env):
    conn = swarm_env["conn"]
    repo = swarm_env["project"] / "repo_git"
    base_sha = _init_git_repo(repo)
    assert _git_cmd(repo, "config", "core.autocrlf", "true").returncode == 0
    assert _git_cmd(repo, "config", "core.quotepath", "true").returncode == 0

    # Land binary, CRLF, and Arabic-named files.
    bin_file = repo / "data.bin"
    bin_file.write_bytes(b"\x00\x01\xff\xfeBIN")
    crlf_file = repo / "win.txt"
    crlf_file.write_bytes(b"line1\r\nline2\r\n")
    ar_name = "ملاحظة.txt"
    (repo / ar_name).write_text("مرحبا\n", encoding="utf-8")
    assert _git_cmd(repo, "add", "data.bin", "win.txt", ar_name).returncode == 0
    assert _git_cmd(repo, "commit", "-m", "swarm landed").returncode == 0
    landed_sha = _git_cmd(repo, "rev-parse", "HEAD").stdout.decode("utf-8").strip()

    # Subsequent user commit so undo uses the revert (reverse-patch) path.
    (repo / "user.txt").write_text("keep me\n", encoding="utf-8")
    assert _git_cmd(repo, "add", "user.txt").returncode == 0
    assert _git_cmd(repo, "commit", "-m", "user followup").returncode == 0

    sid = "sw-git06"
    bus.scope_open(conn, root_swarm_id=sid, vision_anchor="git undo test", owner_session="owner_g06", loop_spec={"project_root": str(repo)})
    bus.runtime_kv_set(conn, sid, "git_base_sha", base_sha)
    bus.runtime_kv_set(conn, sid, "git_landed_sha", landed_sha)
    conn.commit()

    u_res = scope_lc.undo_scope_git(conn, sid, project_root=str(repo))
    assert u_res["ok"] is True, u_res
    assert u_res["method"] == "revert"
    assert not bin_file.exists()
    assert not crlf_file.exists()
    assert not (repo / ar_name).exists()
    assert (repo / "user.txt").is_file()

    # GIT-07: _all_dirty parses rename entries without slicing old_path.
    assert _git_cmd(repo, "mv", "user.txt", "renamed_user.txt").returncode == 0
    dirty = scope_lc._all_dirty(str(repo))
    assert "renamed_user.txt" in dirty
    assert not any(k == "r.txt" for k in dirty)

    # GIT-07: reset branch preserves unrelated user-staged edits.
    repo2 = swarm_env["project"] / "repo_git2"
    base2 = _init_git_repo(repo2)
    (repo2 / "swarm.txt").write_text("swarm\n", encoding="utf-8")
    assert _git_cmd(repo2, "add", "swarm.txt").returncode == 0
    assert _git_cmd(repo2, "commit", "-m", "swarm").returncode == 0
    landed2 = _git_cmd(repo2, "rev-parse", "HEAD").stdout.decode("utf-8").strip()
    (repo2 / "unrelated.txt").write_text("staged user work\n", encoding="utf-8")
    assert _git_cmd(repo2, "add", "unrelated.txt").returncode == 0

    sid2 = "sw-git07"
    bus.scope_open(conn, root_swarm_id=sid2, vision_anchor="reset staged", owner_session="owner_g07", loop_spec={"project_root": str(repo2)})
    bus.runtime_kv_set(conn, sid2, "git_base_sha", base2)
    bus.runtime_kv_set(conn, sid2, "git_landed_sha", landed2)
    conn.commit()
    u2 = scope_lc.undo_scope_git(conn, sid2, project_root=str(repo2))
    assert u2["ok"] is True and u2["method"] == "reset"
    assert not (repo2 / "swarm.txt").exists()
    staged_after = _git_cmd(repo2, "diff", "--cached", "--name-only").stdout.decode("utf-8").splitlines()
    assert "unrelated.txt" in staged_after

    # GIT-07: refuse revert when HEAD does not descend from landed.
    repo3 = swarm_env["project"] / "repo_git3"
    base3 = _init_git_repo(repo3)
    (repo3 / "s3.txt").write_text("s3\n", encoding="utf-8")
    assert _git_cmd(repo3, "add", "s3.txt").returncode == 0
    assert _git_cmd(repo3, "commit", "-m", "s3").returncode == 0
    landed3 = _git_cmd(repo3, "rev-parse", "HEAD").stdout.decode("utf-8").strip()
    assert _git_cmd(repo3, "checkout", "-b", "other", base3).returncode == 0
    (repo3 / "alt.txt").write_text("alt\n", encoding="utf-8")
    assert _git_cmd(repo3, "add", "alt.txt").returncode == 0
    assert _git_cmd(repo3, "commit", "-m", "alt").returncode == 0
    sid3 = "sw-git07d"
    bus.scope_open(conn, root_swarm_id=sid3, vision_anchor="diverged", owner_session="owner_g07d", loop_spec={"project_root": str(repo3)})
    bus.runtime_kv_set(conn, sid3, "git_base_sha", base3)
    bus.runtime_kv_set(conn, sid3, "git_landed_sha", landed3)
    conn.commit()
    u3 = scope_lc.undo_scope_git(conn, sid3, project_root=str(repo3))
    assert u3["ok"] is False and u3["error_code"] == "head_drifted"

    # GIT-08: ambient GIT_DIR/GIT_WORK_TREE/GIT_INDEX_FILE are scrubbed.
    orig_env = {k: os.environ.get(k) for k in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")}
    try:
        os.environ["GIT_DIR"] = "/bogus/git"
        os.environ["GIT_WORK_TREE"] = "/bogus/wt"
        os.environ["GIT_INDEX_FILE"] = "/bogus/idx"
        clean = common._clean_git_env()
        for k in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
            assert k not in clean
        assert clean["GIT_TERMINAL_PROMPT"] == "0"
    finally:
        for k, v in orig_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


# ── OS-03: verbatim \\?\ prefix normalization in confinement_roots ───────────


def test_os03_verbatim_prefix_dangerous_dep_targets():
    assert conf_roots._strip_verbatim_prefix_local(r"\\?\C:\Windows\System32") == r"C:\Windows\System32"
    assert conf_roots._strip_verbatim_prefix_local(r"\\?\UNC\server\share\dir") == r"\\server\share\dir"
    assert conf_roots._is_dangerous_dep_target(Path(r"\\?\C:\Windows\System32")) is True
    assert conf_roots._is_dangerous_dep_target(Path(r"\\?\C:\Program Files\Git")) is True
    assert conf_roots._is_dangerous_dep_target(Path(r"C:\safe\project\.venv")) is False


# ── OS-04: explicit encoding="utf-8", errors="replace" on text=True subprocess ─


def test_os04_lane_c_subprocess_text_calls_specify_utf8_replace():
    targets = [REPO_ROOT / "tools.py", REPO_ROOT / "schemas.py", REPO_ROOT / "commands.py"]
    targets.extend(sorted((REPO_ROOT / "_tools").glob("*.py")))
    violations: list[str] = []
    for fp in targets:
        tree = ast.parse(fp.read_text(encoding="utf-8"), filename=str(fp))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if not (isinstance(func, ast.Attribute) and func.attr == "run" and isinstance(func.value, ast.Name) and func.value.id == "subprocess"):
                continue
            kw = {k.arg: k.value for k in node.keywords if k.arg}
            t_node = kw.get("text")
            if not (isinstance(t_node, ast.Constant) and t_node.value is True):
                continue
            enc = kw.get("encoding")
            err = kw.get("errors")
            enc_ok = isinstance(enc, ast.Constant) and enc.value == "utf-8"
            err_ok = isinstance(err, ast.Constant) and err.value == "replace"
            if not (enc_ok and err_ok):
                violations.append(f"{fp.relative_to(REPO_ROOT)}:{node.lineno}")
    assert not violations, f"subprocess.run(text=True) missing encoding='utf-8', errors='replace': {violations}"
