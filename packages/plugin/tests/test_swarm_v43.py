"""4.3.0: the three things the console has that this plugin was missing.

A live per-member trace (the console tails transcripts for it), a plan whose
state is derived instead of hand-maintained, and a verification gate that is a
message kind rather than a magic string. Plus ``hive_diff``: the working tree,
labelled honestly as evidence rather than per-worker attribution.
"""

from __future__ import annotations

import json
import subprocess
import time

from _kit import load as _load


def _wire(tmp_path, monkeypatch):
    tools = _load("tools")
    monkeypatch.setattr(tools, "_db_path", lambda: str(tmp_path / "t.db"))
    init = _load("__init__")
    init._REARM.clear()
    return tools, init


def _spawn(init, parent: str, child: str, role: str, goal: str = "work", subagent: str = "sa"):
    init._on_subagent_start(
        parent_session_id=parent,
        parent_turn_id=f"{parent}:t",
        child_session_id=child,
        child_subagent_id=f"{subagent}-{child[-4:]}",
        child_role=role,
        child_goal=goal,
    )


def _wave(tmp_path, monkeypatch):
    tools, init = _wire(tmp_path, monkeypatch)
    parent, coord, worker = "sess-parent", "sess-coord", "sess-worker"
    _spawn(init, parent, coord, "coordinator", "own the wave", "sa-c")
    _spawn(init, coord, worker, "backend", "one lane", "sa-w")
    return tools, init, parent, coord, worker


# ── 1. the trace: what the child actually ran ──────────────────────────────


def test_the_hook_records_a_childs_tool_calls_and_trace_reads_them(tmp_path, monkeypatch):
    tools, init, parent, coord, worker = _wave(tmp_path, monkeypatch)

    init._on_transform_tool_result(
        tool_name="read_file",
        args={"path": "src/Handler.java"},
        result="ok",
        session_id=worker,
        status="ok",
    )
    init._on_transform_tool_result(
        tool_name="terminal",
        args={"command": "pytest -q"},
        result="ok",
        session_id=worker,
        status="ok",
    )

    out = json.loads(tools.hive_trace({"member": "backend"}, session_id=coord))

    assert out["ok"] is True
    assert [e["tool"] for e in out["events"]] == ["terminal", "read_file"]  # newest first
    assert out["events"][0]["target"] == "pytest -q"
    assert out["events"][1]["target"] == "src/Handler.java"
    assert out["events"][0]["member"] == "backend"
    assert out["newest_age_s"] is not None


def test_a_failed_tool_is_recorded_and_own_tools_are_not(tmp_path, monkeypatch):
    tools, init, parent, coord, worker = _wave(tmp_path, monkeypatch)

    init._on_transform_tool_result(
        tool_name="terminal", args={"command": "make"}, result="boom", session_id=worker, status="error"
    )
    init._on_transform_tool_result(
        tool_name="hive_post", args={"subject": "hi"}, result="{}", session_id=worker, status="ok"
    )

    out = json.loads(tools.hive_trace({}, session_id=coord))
    tools_seen = [e["tool"] for e in out["events"]]
    assert tools_seen == ["terminal"]
    assert out["events"][0]["status"] == "error"


def test_an_active_lane_with_no_activity_is_flagged_stalled(tmp_path, monkeypatch):
    tools, init, parent, coord, worker = _wave(tmp_path, monkeypatch)
    init._on_transform_tool_result(
        tool_name="terminal", args={"command": "sleep"}, result="ok", session_id=worker, status="ok"
    )

    bus = _load("bus")
    conn = bus.connect(str(tmp_path / "t.db"))
    try:
        # quiet past the stall window but short of the sleep window: an active
        # lane that stopped working, not one that has gone to bed
        quiet = time.time() - (bus.STALL_AFTER_SECONDS + 60)
        # 4.9.0: tool events are batched in process, so land the buffer before
        # rewriting the clock — otherwise the flush re-inserts a fresh event.
        bus.flush_events(conn)
        conn.execute("UPDATE events SET ts = ? WHERE child_session = ?", (quiet, worker))
        conn.execute(
            "UPDATE roster SET started_ts = ?, last_seen_ts = ? WHERE child_session = ?",
            (quiet, quiet, worker),
        )
        conn.commit()
        st = bus.status(conn, parent)
    finally:
        conn.close()

    stalled = st["stalled"]
    assert worker in stalled
    assert coord not in stalled

    out = json.loads(tools.hive_trace({"member": "backend"}, session_id=coord))
    assert out["stalled"] is True
    assert out["newest_age_s"] > 420


# ── 2. the plan derives itself ─────────────────────────────────────────────


def test_a_threads_state_comes_from_its_owners_newest_post(tmp_path, monkeypatch):
    tools, init, parent, coord, worker = _wave(tmp_path, monkeypatch)

    made = json.loads(
        tools.hive_plan(
            {
                "action": "set",
                "threads": [
                    {"id": "api", "title": "API contract", "owner": "backend"},
                    {"id": "ship", "title": "Ship it", "owner": "coordinator"},
                ],
            },
            session_id=coord,
        )
    )
    assert made["ok"] is True
    assert {t["thread_id"]: t["derived"] for t in made["threads"]} == {"api": "pending", "ship": "pending"}

    json.loads(tools.hive_post({"kind": "need_decision", "subject": "which db?", "body": "?"}, session_id=worker))
    json.loads(tools.hive_post({"kind": "progress", "subject": "moving", "body": "…"}, session_id=coord))

    shown = json.loads(tools.hive_plan({"action": "show"}, session_id=coord))
    states = {t["thread_id"]: t["derived"] for t in shown["threads"]}
    assert states == {"api": "blocked", "ship": "active"}
    assert shown["summary"]["blocked"] == 1

    json.loads(tools.hive_post({"kind": "task_done", "subject": "done", "body": "cast landed"}, session_id=worker))
    assert {t["thread_id"]: t["derived"] for t in json.loads(tools.hive_plan({}, session_id=coord))["threads"]}["api"] == "done"


def test_an_explicit_done_sticks(tmp_path, monkeypatch):
    tools, init, parent, coord, worker = _wave(tmp_path, monkeypatch)
    json.loads(
        tools.hive_plan(
            {"action": "set", "threads": [{"id": "docs", "title": "Docs", "owner": "backend", "state": "done"}]},
            session_id=coord,
        )
    )
    out = json.loads(tools.hive_plan({}, session_id=coord))
    assert out["threads"][0]["derived"] == "done"


# ── 3. close needs a second pair of eyes ───────────────────────────────────


def test_close_is_refused_while_done_is_only_the_authors_word(tmp_path, monkeypatch):
    tools, init, parent, coord, worker = _wave(tmp_path, monkeypatch)
    json.loads(tools.hive_post({"kind": "task_done", "subject": "cast fixed", "body": "tests pass"}, session_id=worker))

    refused = json.loads(tools.hive_close({}, session_id=coord))

    assert refused["ok"] is False
    assert "verdict" in refused["error"] and "force=true" in refused["error"]
    assert json.loads(tools.hive_status({}, session_id=parent))["closed"] is False


def test_a_verdict_from_a_non_author_opens_the_gate(tmp_path, monkeypatch):
    tools, init, parent, coord, worker = _wave(tmp_path, monkeypatch)
    json.loads(tools.hive_post({"kind": "task_done", "subject": "cast fixed", "body": "tests pass"}, session_id=worker))

    json.loads(tools.hive_post({"kind": "verdict", "subject": "PASS", "body": "re-ran the suite myself"}, session_id=coord))
    closed = json.loads(tools.hive_close({}, session_id=coord))

    assert closed["ok"] is True
    assert closed["verified"] is True and closed["verdicts"] == [coord]


def test_an_author_cannot_verify_itself(tmp_path, monkeypatch):
    tools, init, parent, coord, worker = _wave(tmp_path, monkeypatch)
    json.loads(tools.hive_post({"kind": "task_done", "subject": "cast fixed", "body": "tests pass"}, session_id=worker))
    json.loads(tools.hive_post({"kind": "verdict", "subject": "PASS", "body": "trust me"}, session_id=worker))

    refused = json.loads(tools.hive_close({}, session_id=coord))
    assert refused["ok"] is False


def test_force_closes_and_the_board_says_it_was_unverified(tmp_path, monkeypatch):
    tools, init, parent, coord, worker = _wave(tmp_path, monkeypatch)
    json.loads(tools.hive_post({"kind": "task_done", "subject": "cast fixed", "body": "tests pass"}, session_id=worker))

    closed = json.loads(tools.hive_close({"force": True, "reason": "owner said ship"}, session_id=coord))

    assert closed["ok"] is True and closed["verified"] is False
    board = json.loads(tools.hive_read({}, session_id=parent))
    assert any("WITHOUT verification" in m["body"] for m in board["messages"])


def test_a_wave_with_nothing_reported_done_closes_without_a_verdict(tmp_path, monkeypatch):
    tools, init, parent, coord, worker = _wave(tmp_path, monkeypatch)
    closed = json.loads(tools.hive_close({}, session_id=coord))
    assert closed["ok"] is True and closed["verified"] is True


# ── 4. hive_diff: evidence, labelled as evidence ───────────────────────────


def test_diff_refuses_somewhere_git_has_no_repo(tmp_path, monkeypatch):
    tools, init, parent, coord, worker = _wave(tmp_path, monkeypatch)
    # 4.8.0: hive_diff only reads inside its allowlist (cwd + this variable).
    monkeypatch.setenv("HERMES_SWARM_DIFF_ROOTS", str(tmp_path))
    out = json.loads(tools.hive_diff({"workdir": str(tmp_path)}, session_id=coord))
    assert out["ok"] is False and "not inside a git repository" in out["error"]


def test_diff_reports_the_working_tree_of_a_real_repo(tmp_path, monkeypatch):
    tools, init, parent, coord, worker = _wave(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "handler.py").write_text("print('hi')\n", encoding="utf-8")
    # 4.8.0: hive_diff only reads inside its allowlist (cwd + this variable).
    monkeypatch.setenv("HERMES_SWARM_DIFF_ROOTS", str(tmp_path))

    out = json.loads(tools.hive_diff({"workdir": str(repo), "member": "backend"}, session_id=coord))

    assert out["ok"] is True
    assert out["root"].replace("\\", "/").endswith("repo")
    assert "handler.py" in out["status"]
    assert out["member"] == "backend"
    assert "evidence" in out["note"]
