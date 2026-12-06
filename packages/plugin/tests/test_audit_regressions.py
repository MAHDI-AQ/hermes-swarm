"""4.8.0 — the six defects an audit reproduced, one test each.

Every test here was written against 4.7.0 and failed there; each names the
behaviour rather than the implementation, so the fix can move underneath it.

| defect | what it cost |
|---|---|
| C1 | ``hive_inbox(channel=…)`` advanced one global cursor: mail in the other channels vanished |
| C2 | injecting a steer acknowledged every earlier message with it |
| C3 | the close gate read *that* a verdict existed, never *what* it said: a FAIL closed a wave "verified" |
| C4 | claims were keyed by ``"<lane> <last8>"``, so a rename orphaned them |
| C5 | ``hive_read`` was room-wide for everyone: a worker read the primary's private mail |
| C6 | ``hive_diff`` ran git in any directory a model named, honouring repo textconv drivers |
"""

from __future__ import annotations

import json
import os
import subprocess

from _kit import load as _load


# ── helpers ─────────────────────────────────────────────────────────────────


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
    """A room with a coordinator and one worker under it, built by the hooks."""
    tools, init = _wire(tmp_path, monkeypatch)
    parent, coord, worker = "sess-parent", "sess-coord", "sess-worker"
    _spawn(init, parent, coord, "coordinator", "own the wave", "sa-c")
    _spawn(init, coord, worker, "backend", "one lane", "sa-w")
    return tools, init, parent, coord, worker


def _j(out: str) -> dict:
    return json.loads(out)


def _conn(tmp_path):
    return _load("bus").connect(str(tmp_path / "t.db"))


# ── C1: a channel read must not eat the other channels ─────────────────────


def test_cursor_channel_isolation(tmp_path, monkeypatch):
    tools, init, _parent, coord, worker = _wave(tmp_path, monkeypatch)
    _j(tools.hive_post({"kind": "finding", "subject": "main", "body": "on main", "to": "backend"}, session_id=coord))
    _j(tools.hive_post({"kind": "finding", "subject": "db", "body": "on db", "channel": "db", "to": "backend"}, session_id=coord))

    on_db = _j(tools.hive_inbox({"channel": "db"}, session_id=worker))
    assert [m["subject"] for m in on_db["messages"]] == ["db"]

    # the main-channel mail was never read: an unfiltered read must still deliver it
    rest = _j(tools.hive_inbox({}, session_id=worker))
    assert [m["subject"] for m in rest["messages"]] == ["main"]

    # ... and reading the board unfiltered does not resurrect what was read
    assert _j(tools.hive_inbox({}, session_id=worker))["count"] == 0
    assert _j(tools.hive_inbox({"channel": "db"}, session_id=worker))["count"] == 0


def test_cursor_channel_rows_are_per_channel(tmp_path, monkeypatch):
    """The store keeps one cursor row per (member, channel) plus the ``*`` row."""
    tools, init, _parent, coord, worker = _wave(tmp_path, monkeypatch)
    _j(tools.hive_post({"kind": "finding", "body": "x", "channel": "db", "to": "backend"}, session_id=coord))
    _j(tools.hive_inbox({"channel": "db"}, session_id=worker))

    conn = _conn(tmp_path)
    try:
        channels = {
            row["channel"]
            for row in conn.execute(
                "SELECT channel FROM cursors WHERE child_session=?", (worker,)
            )
        }
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(cursors)")}
    finally:
        conn.close()
    assert "channel" in cols
    assert "db" in channels


# ── C2: a steer acknowledges itself, not the mailbox ──────────────────────


def test_steer_does_not_eat_mail(tmp_path, monkeypatch):
    """3 unread directives, then a steer: injecting the steer used to ack them all.

    The wake preview only counts what may wake the reader (a coordinator is
    woken by need_decision / task_done / steer), so the three directives are
    unread but not previewed — and the steer, being the newest, was acked with
    the one global cursor, silently marking the directives read.
    """
    tools, init, parent, coord, _worker = _wave(tmp_path, monkeypatch)
    bus = _load("bus")
    room = parent

    for i in range(3):
        _j(tools.hive_post({"kind": "directive", "subject": f"order {i}", "body": "do it", "to": "coordinator"}, session_id=parent))
    steer = _j(tools.hive_post({"kind": "steer", "body": "stop touching the schema", "to": "coordinator"}, session_id=parent))

    conn = _conn(tmp_path)
    try:
        before = bus.unread_count(conn, room, coord)
        assert before == 4  # the three directives plus the steer

        # the injection path is the only thing that acks a steer
        line = init._wake_line(conn, coord)
        assert line and f"STEER #{steer['message_id']}" in line

        after = bus.unread_count(conn, room, coord)
        delivered = [m["kind"] for m in bus.inbox(conn, room, coord)["messages"]]
    finally:
        conn.close()

    assert after == 3, f"the steer swallowed {before - after - 1} messages it never showed"
    assert "steer" not in delivered
    assert delivered == ["directive", "directive", "directive"]


# ── C3: a verdict says WHAT it decided, and about what ────────────────────


def test_verdict_pass_fail_semantics(tmp_path, monkeypatch):
    tools, init, _parent, coord, worker = _wave(tmp_path, monkeypatch)

    done = _j(tools.hive_post({"kind": "task_done", "subject": "cast fixed", "body": "tests pass"}, session_id=worker))
    seq = done["message_id"]

    fail = _j(
        tools.hive_post(
            {"kind": "verdict", "subject": "FAIL", "body": f"of={seq} the suite is red", "to": "coordinator"},
            session_id=coord,
        )
    )
    assert fail["ok"] is True

    refused = _j(tools.hive_close({}, session_id=coord))
    assert refused["ok"] is False
    assert "FAIL" in refused["error"] and "suite is red" in refused["error"]

    # a PASS about that same report is what opens the gate
    _j(tools.hive_post({"kind": "verdict", "subject": "PASS", "body": f"of={seq}", "to": "coordinator"}, session_id=coord))
    closed = _j(tools.hive_close({}, session_id=coord))
    assert closed["ok"] is True and closed["verified"] is True


def test_a_verdict_about_an_older_report_does_not_unlock_a_newer_one(tmp_path, monkeypatch):
    tools, init, _parent, coord, worker = _wave(tmp_path, monkeypatch)

    first = _j(tools.hive_post({"kind": "task_done", "subject": "step 1", "body": "ok"}, session_id=worker))
    _j(tools.hive_post({"kind": "verdict", "subject": "PASS", "body": f"of={first['message_id']}"}, session_id=coord))
    _j(tools.hive_post({"kind": "task_done", "subject": "step 2", "body": "also ok"}, session_id=worker))

    refused = _j(tools.hive_close({}, session_id=coord))
    assert refused["ok"] is False
    assert "step 2" in refused["error"] or "no verdict" in refused["error"]


def test_a_verdict_about_nothing_is_refused(tmp_path, monkeypatch):
    tools, init, _parent, coord, worker = _wave(tmp_path, monkeypatch)
    out = _j(tools.hive_post({"kind": "verdict", "subject": "PASS", "body": "of=9999"}, session_id=coord))
    assert out["ok"] is False and "task_done" in out["error"]


# ── C4: a claim survives a rename ─────────────────────────────────────────


def test_claim_survives_rename(tmp_path, monkeypatch):
    tools, init, parent, coord, worker = _wave(tmp_path, monkeypatch)

    held = _j(tools.hive_claim({"action": "claim", "item": "handler.py", "ttl": 600}, session_id=worker))
    assert held["ok"] is True

    renamed = _j(tools.hive_rename({"member": "backend", "new_name": "api-cast"}, session_id=coord))
    assert renamed["ok"] is True and renamed["name"] == "api-cast"

    # renewal is the holder's own claim, whatever it is called now
    again = _j(tools.hive_claim({"action": "claim", "item": "handler.py", "ttl": 600}, session_id=worker))
    assert again["ok"] is True, again

    claims = _j(tools.hive_claim({"action": "list"}, session_id=parent))["claims"]
    row = next(c for c in claims if c["item"] == "handler.py")
    assert row.get("holder_label") == "api-cast"

    assert _j(tools.hive_release({"item": "handler.py"}, session_id=worker))["ok"] is True


# ── C5: a worker reads what is addressed to it ────────────────────────────


def test_worker_read_fence(tmp_path, monkeypatch):
    tools, init, parent, coord, worker = _wave(tmp_path, monkeypatch)
    _j(tools.hive_post({"kind": "need_decision", "subject": "budget", "body": "PRIVATE to chat: budget is tight", "to": "primary"}, session_id=coord))
    _j(tools.hive_post({"kind": "progress", "subject": "public", "body": "lane is green"}, session_id=coord))

    seen = _j(tools.hive_read({"limit": 50}, session_id=worker))
    bodies = [m["body"] for m in seen["messages"]]
    assert any("lane is green" in b for b in bodies)
    assert not any("PRIVATE to chat" in b for b in bodies), bodies

    wide = _j(tools.hive_read({"all": True}, session_id=worker))
    assert wide["ok"] is False and "primary" in wide["error"]

    # the ranks that own the room still see all of it
    assert any("PRIVATE to chat" in m["body"] for m in _j(tools.hive_read({"all": True}, session_id=parent))["messages"])
    assert any("PRIVATE to chat" in m["body"] for m in _j(tools.hive_read({"all": True}, session_id=coord))["messages"])


# ── C6: git runs only where it was told it may ────────────────────────────


def test_diff_confinement(tmp_path, monkeypatch):
    tools, init, _parent, coord, _worker = _wave(tmp_path, monkeypatch)
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    subprocess.run(["git", "init", "-q", str(allowed)], check=True)
    monkeypatch.chdir(allowed)  # the session's cwd is the only root hive_diff reads

    refused = _j(tools.hive_diff({"workdir": str(outside)}, session_id=coord))
    assert refused["ok"] is False
    assert "working directory" in refused["error"]

    repo = allowed / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "handler.py").write_text("print('hi')\n", encoding="utf-8")
    monkeypatch.chdir(repo)
    ok = _j(tools.hive_diff({"workdir": str(repo)}, session_id=coord))
    assert ok["ok"] is True and "handler.py" in ok["status"]


def test_diff_reads_the_repo_the_working_directory_belongs_to(tmp_path, monkeypatch):
    """A gateway started in a subdirectory must still read its own project."""
    tools, init, _parent, coord, _worker = _wave(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    (repo / "sub").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "sub" / "handler.py").write_text("print('hi')\n", encoding="utf-8")
    monkeypatch.chdir(repo / "sub")

    out = _j(tools.hive_diff({"workdir": str(repo)}, session_id=coord))
    assert out["ok"] is True and out["root"].endswith("repo")

    outside = tmp_path / "elsewhere"
    outside.mkdir()
    subprocess.run(["git", "init", "-q", str(outside)], check=True)
    assert _j(tools.hive_diff({"workdir": str(outside)}, session_id=coord))["ok"] is False


def test_diff_hardens_the_git_command_line(tmp_path, monkeypatch):
    """A repo cannot hand git a program to run: no textconv, no external diff.

    Measured on this git build: ``git diff --stat`` did *not* exec a repo's
    ``diff.external`` or textconv driver (only plain ``git diff`` does), so this
    test asserts the argv rather than a side effect — the flags are what keep
    the door shut if a future read ever asks git for a patch.
    """
    tools, init, _parent, coord, _worker = _wave(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    monkeypatch.chdir(repo)

    seen: list[list[str]] = []
    real_run = subprocess.run

    class _Done:
        returncode = 0
        stdout = ""
        stderr = ""

    def _capture(argv, *a, **kw):
        if isinstance(argv, list) and argv and argv[0] == "git":
            seen.append(list(argv))
            return _Done()
        return real_run(argv, *a, **kw)

    monkeypatch.setattr(tools.subprocess, "run", _capture)
    out = _j(tools.hive_diff({"workdir": str(repo)}, session_id=coord))
    assert out["ok"] is True

    diffs = [argv for argv in seen if "diff" in argv]
    assert diffs, "no git diff was run"
    for argv in diffs:
        assert "--no-textconv" in argv
        assert "diff.external=" in argv and "core.hooksPath=" in argv
