"""6.0 — the substrate: one timeline, artifacts that replace, steps that carry state.

Nothing user-visible happens in this release. What it buys is that the things
above it become *checkable*: a wave can be told apart from a bag of messages,
and a retried result cannot become two results.
"""

from __future__ import annotations

import json
import sqlite3

from _kit import load as _load


def _bus(tmp_path, name: str = "t.db"):
    bus = _load("bus")
    return bus, bus.connect(str(tmp_path / name))


def _room(conn, bus, name: str = "chat-a", child: str = "lane-a") -> str:
    bus.ensure_swarm(conn, name)
    bus.register_child(conn, name, child, "sa-1", "backend", "goal", "leaf", name)
    return name


# ── one order across tables ─────────────────────────────────────────────────


def test_the_timeline_orders_talk_and_work_on_one_sequence(tmp_path):
    """A message, a tool call and an artifact must be comparable.

    Each table has its own rowid, so without a shared counter there is no way to
    say that the tool call happened *after* the message that asked for it — and
    a trajectory that cannot be ordered cannot be graded or replayed.
    """
    bus, conn = _bus(tmp_path)
    try:
        room = _room(conn, bus)
        bus.post(conn, room, "backend", "leaf", "progress", "start", "working", sender_session="lane-a")
        bus.record_event(conn, room, "lane-a", "terminal", "pytest -q", "ok")
        bus.flush_events(conn)
        bus.artifact_add(conn, room, "lane-a", "patch", "patch", "diff --git a b", step_id=1)
        bus.post(conn, room, "backend", "leaf", "task_done", "done", "shipped", sender_session="lane-a")

        rows = bus.trail_window(conn, room)
        assert [r["kind"] for r in rows] == ["message", "tool", "artifact", "message"]
        seqs = [r["seq"] for r in rows]
        assert seqs == sorted(seqs)
        assert len(set(seqs)) == len(seqs)
        assert {r["actor"] for r in rows} == {"lane-a"}
        assert bus.trail_head(conn, room) == seqs[-1]
    finally:
        conn.close()


def test_the_timeline_survives_a_reconnect(tmp_path):
    bus, conn = _bus(tmp_path)
    room = _room(conn, bus)
    bus.post(conn, room, "backend", "leaf", "progress", "a", "one", sender_session="lane-a")
    head = bus.trail_head(conn, room)
    conn.close()

    bus2, conn2 = _bus(tmp_path)
    try:
        assert bus2.trail_head(conn2, room) == head
        bus2.post(conn2, room, "backend", "leaf", "progress", "b", "two", sender_session="lane-a")
        later = bus2.trail_window(conn2, room, after=head)
        assert [r["detail"] for r in later] == ["progress"]
        assert later[0]["seq"] > head
    finally:
        conn2.close()


def test_the_counter_is_a_single_row(tmp_path):
    """A per-row counter would drift the moment two writers interleave."""
    bus, conn = _bus(tmp_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM counters").fetchone()[0] == 1
        room = _room(conn, bus)
        for i in range(3):
            bus.post(conn, room, "backend", "leaf", "progress", str(i), "x", sender_session="lane-a")
        assert conn.execute("SELECT n FROM counters").fetchone()[0] >= 3
    finally:
        conn.close()


# ── artifacts: typed output, replace on retry ───────────────────────────────


def test_a_retried_result_replaces_instead_of_doubling(tmp_path):
    """Resume-after-crash is the documented way to get two of one artifact."""
    bus, conn = _bus(tmp_path)
    try:
        room = _room(conn, bus)
        first = bus.artifact_add(conn, room, "lane-a", "report", "report", "v1", step_id=1)
        second = bus.artifact_add(conn, room, "lane-a", "report", "report", "v2", step_id=1)
        assert second["replaced"] is True
        assert second["id"] == first["id"]
        assert conn.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0] == 1
        assert bus.artifact_get(conn, room, "report", 1)["body"] == "v2"

        # A different attempt is a different fact, and must not overwrite.
        third = bus.artifact_add(conn, room, "lane-a", "report", "report", "v3", step_id=1, attempt=2)
        assert third["id"] != first["id"]
        assert conn.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0] == 2
    finally:
        conn.close()


def test_artifacts_are_typed_and_bounded(tmp_path):
    bus, conn = _bus(tmp_path)
    try:
        room = _room(conn, bus)
        try:
            bus.artifact_add(conn, room, "lane-a", "x", "not-a-type", "body")
        except ValueError as exc:
            assert "artifact type" in str(exc)
        else:  # pragma: no cover
            raise AssertionError("an unknown artifact type must be refused")
        try:
            bus.artifact_add(conn, room, "lane-a", "x", "result", "y" * (bus.MAX_ARTIFACT_BODY + 1))
        except ValueError as exc:
            assert "write it to a file" in str(exc)
        else:  # pragma: no cover
            raise AssertionError("an oversized body must be refused")
    finally:
        conn.close()


# ── a step carries its contract, and "done" is refused until it is met ──────


def _wired(tmp_path, monkeypatch):
    tools, mod, bus = _load("tools"), _load("__init__"), _load("bus")
    monkeypatch.setattr(tools, "_db_path", lambda: str(tmp_path / "t.db"))
    return tools, mod, bus, bus.connect(str(tmp_path / "t.db"))


def _lane_on_step(conn, bus, swarm="chat-a", lane="lane-a", role="author", gate=None):
    bus.register_slot(conn, swarm, role, goal="produce the thing")
    bus.register_child(conn, swarm, lane, "sa-1", role, "goal", "leaf", swarm)
    slot = bus.claim_slot(conn, swarm, lane, role)
    if gate is not None:
        conn.execute("UPDATE slots SET gate=? WHERE slot_id=?", (gate, slot["slot_id"]))
        conn.commit()
    return int(slot["slot_id"])


def test_a_lane_learns_its_contract_from_one_brief(tmp_path, monkeypatch):
    tools, _, bus, conn = _wired(tmp_path, monkeypatch)
    try:
        bus.ensure_swarm(conn, "chat-a")
        bus.set_wave(conn, "chat-a", template="chain", goal="ship it", acceptance="tests green")
        sid = _lane_on_step(conn, bus, gate='{"kind":"artifact","name":"result"}')
        out = json.loads(tools.hive_brief({}, session_id="lane-a"))
    finally:
        conn.close()
    assert out["ok"] is True
    assert out["step"]["id"] == sid
    assert out["step"]["goal"] == "produce the thing"
    assert out["wave"]["goal"] == "ship it"
    assert out["gate"]["ok"] is False
    assert "hive_result" in out["gate"]["need"]
    assert out["legal_moves"] == ["complete", "fail", "skip", "waiting"]


def test_a_result_satisfies_the_gate_and_a_retry_does_not_double_it(tmp_path, monkeypatch):
    tools, _, bus, conn = _wired(tmp_path, monkeypatch)
    try:
        bus.ensure_swarm(conn, "chat-a")
        _lane_on_step(conn, bus, gate='{"kind":"artifact","name":"result"}')
        first = json.loads(tools.hive_result({"name": "result", "body": "v1"}, session_id="lane-a"))
        second = json.loads(tools.hive_result({"name": "result", "body": "v2"}, session_id="lane-a"))
        count = conn.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0]
        body = conn.execute("SELECT body FROM artifacts").fetchone()[0]
    finally:
        conn.close()
    assert first["gate"]["ok"] is True
    assert second["artifact"]["replaced"] is True
    assert count == 1 and body == "v2"


def test_complete_is_refused_while_the_gate_is_open(tmp_path, monkeypatch):
    tools, _, bus, conn = _wired(tmp_path, monkeypatch)
    try:
        bus.ensure_swarm(conn, "chat-a")
        _lane_on_step(conn, bus, gate='{"kind":"artifact","name":"result"}')
        refused = json.loads(tools.hive_step({"action": "complete"}, session_id="lane-a"))
        tools.hive_result({"name": "result", "body": "the work"}, session_id="lane-a")
        accepted = json.loads(tools.hive_step({"action": "complete"}, session_id="lane-a"))
    finally:
        conn.close()
    assert refused["ok"] is False and "gate is open" in refused["error"]
    assert accepted["ok"] is True and accepted["state"] == "done"


def test_a_worker_may_not_move_someone_elses_step(tmp_path, monkeypatch):
    tools, _, bus, conn = _wired(tmp_path, monkeypatch)
    try:
        bus.ensure_swarm(conn, "chat-a")
        mine = _lane_on_step(conn, bus, lane="lane-a")
        bus.register_slot(conn, "chat-a", "other", goal="elsewhere")
        other = bus.slots(conn, "chat-a")[-1]["slot_id"]
        refused = json.loads(tools.hive_step({"action": "start", "id": other}, session_id="lane-a"))
        ok = json.loads(tools.hive_step({"action": "start", "id": mine}, session_id="lane-a"))
    finally:
        conn.close()
    assert refused["ok"] is False and "own step" in refused["error"]
    assert ok["ok"] is True


# ── evidence is a command that ran, not a sentence ─────────────────────────


def test_evidence_means_a_command_that_ran(tmp_path, monkeypatch):
    """A lane cannot complete a step by saying the tests passed.

    The gate reads the event the tool call wrote, so the only way through is to
    run the command and let it be observed — and a failing run does not count.
    """
    tools, _, bus, conn = _wired(tmp_path, monkeypatch)
    try:
        bus.ensure_swarm(conn, "chat-a")
        _lane_on_step(conn, bus, gate=json.dumps({"kind": "evidence", "match": "pytest"}))

        refused = json.loads(tools.hive_step({"action": "complete"}, session_id="lane-a"))
        bus.record_event(conn, "chat-a", "lane-a", "terminal", "ls -la", "ok")
        bus.flush_events(conn)
        wrong_command = json.loads(tools.hive_step({"action": "complete"}, session_id="lane-a"))

        bus.record_event(conn, "chat-a", "lane-a", "terminal", "pytest -q", "error")
        bus.flush_events(conn)
        failed_run = json.loads(tools.hive_step({"action": "complete"}, session_id="lane-a"))

        bus.record_event(conn, "chat-a", "lane-a", "terminal", "pytest -q", "ok")
        bus.flush_events(conn)
        accepted = json.loads(tools.hive_step({"action": "complete"}, session_id="lane-a"))
    finally:
        conn.close()
    assert refused["ok"] is False and "run 'pytest'" in refused["error"]
    assert wrong_command["ok"] is False
    assert failed_run["ok"] is False
    assert accepted["ok"] is True and accepted["state"] == "done"


def test_metrics_pair_done_with_what_was_never_shown(tmp_path):
    """done_rate flatters a system that stops early, so it never travels alone."""
    bus, conn = _bus(tmp_path)
    try:
        bus.ensure_swarm(conn, "chat-a")
        for role in ("a", "b"):
            connector = bus.register_slot(conn, "chat-a", role, goal="x")
            conn.execute("UPDATE slots SET gate=? WHERE slot_id=?", ('{"kind":"artifact"}', connector["slot_id"]))
        bus.register_child(conn, "chat-a", "lane-a", "sa-1", "a", "goal", "leaf", "chat-a")
        bus.claim_slot(conn, "chat-a", "lane-a", "a")
        bus.artifact_add(conn, "chat-a", "lane-a", "result", "result", "done it", step_id=1)
        conn.execute("UPDATE slots SET status='done' WHERE slot_id IN (1, 2)")
        conn.commit()
        m = bus.metrics(conn, "chat-a")
    finally:
        conn.close()
    assert m["steps"]["done"] == 2
    assert m["unverified_completion_rate"] == 0.5
    assert m["messages_per_done_step"] == 0.0
    assert "never whether" in m["note"]


# ── close refuses an unfinished wave ───────────────────────────────────────


def test_close_refuses_while_a_step_is_running(tmp_path, monkeypatch):
    tools, _, bus, conn = _wired(tmp_path, monkeypatch)
    try:
        bus.ensure_swarm(conn, "chat-a")
        _lane_on_step(conn, bus, gate='{"kind":"artifact","name":"result"}')
    finally:
        conn.close()
    out = json.loads(tools.hive_close({}, session_id="chat-a"))
    assert out["ok"] is False
    assert "unfinished" in out["error"] and "step 1" in out["error"]


def test_close_refuses_a_done_step_with_nothing_behind_it(tmp_path, monkeypatch):
    tools, _, bus, conn = _wired(tmp_path, monkeypatch)
    try:
        bus.ensure_swarm(conn, "chat-a")
        sid = _lane_on_step(conn, bus, gate='{"kind":"artifact","name":"result"}')
        # Force the state the plugin must not accept: done, with no evidence at all.
        conn.execute("UPDATE slots SET status='done' WHERE slot_id=?", (sid,))
        conn.commit()
    finally:
        conn.close()
    out = json.loads(tools.hive_close({}, session_id="chat-a"))
    assert out["ok"] is False
    assert "without what their gate asked for" in out["error"]


def test_an_old_pending_plan_does_not_block_a_close(tmp_path, monkeypatch):
    """A legacy plan slot is not a declared step, so it must not wedge a wave."""
    tools, _, bus, conn = _wired(tmp_path, monkeypatch)
    try:
        bus.ensure_swarm(conn, "chat-a")
        bus.register_child(conn, "chat-a", "lane-a", "sa-1", "backend", "goal", "leaf", "chat-a")
        bus.register_slot(conn, "chat-a", "unused", goal="never started")
    finally:
        conn.close()
    out = json.loads(tools.hive_close({}, session_id="chat-a"))
    assert out["ok"] is True


# ── the three templates ────────────────────────────────────────────────────


def test_the_three_shapes_lay_out_steps_that_carry_their_own_gates(tmp_path):
    bus, conn = _bus(tmp_path)
    try:
        bus.ensure_swarm(conn, "chain")
        chain = bus.template_steps(conn, "chain", "chain", ["a", "b", "c"])
        bus.ensure_swarm(conn, "fan")
        fan = bus.template_steps(conn, "fan", "fanout", ["x", "y", "z"])
        bus.ensure_swarm(conn, "rev")
        rev = bus.template_steps(conn, "rev", "review-loop", [])

        assert [s["role"] for s in chain] == ["a", "b", "c"]
        assert all(s["gate"]["kind"] == "artifact" for s in chain)
        deps = [conn.execute("SELECT depends_on FROM slots WHERE slot_id=?", (s["id"],)).fetchone()[0] for s in chain]
        assert deps == [0, chain[0]["id"], chain[1]["id"]]

        assert len(fan) == 4 and fan[-1]["kind"] == "gate"
        assert fan[-1]["gate"] == {"kind": "all", "of": [s["id"] for s in fan[:3]]}

        assert [s["role"] for s in rev] == ["author", "judge", "author"]
        assert rev[1]["gate"]["kind"] == "verdict"
    finally:
        conn.close()


def test_an_unknown_template_is_refused_with_the_three_that_exist(tmp_path):
    bus, conn = _bus(tmp_path)
    try:
        bus.ensure_swarm(conn, "chat-a")
        try:
            bus.template_steps(conn, "chat-a", "hierarchical", [])
        except ValueError as exc:
            message = str(exc)
        else:  # pragma: no cover
            raise AssertionError("an unknown template must be refused")
    finally:
        conn.close()
    assert "chain" in message and "fanout" in message and "review-loop" in message


def test_the_plan_tool_declares_a_shape_in_one_call(tmp_path, monkeypatch):
    tools, _, bus, conn = _wired(tmp_path, monkeypatch)
    try:
        bus.ensure_swarm(conn, "chat-a")
        out = json.loads(
            tools.hive_plan(
                {"template": "fanout", "lanes": ["a", "b"], "goal": "breadth", "acceptance": "two reads"},
                session_id="chat-a",
            )
        )
    finally:
        conn.close()
    assert out["ok"] is True and out["template"] == "fanout"
    assert len(out["steps"]) == 3  # two slices plus the join
    assert out["wave"]["goal"] == "breadth"


# ── an older database is widened, not replaced ──────────────────────────────


def test_an_older_room_is_widened_in_place(tmp_path):
    """The installed plugin keeps its database; a migration must be in-place.

    This builds the pre-6.0 shape of the three tables that gain columns and
    asserts the room still opens, keeps its rows, and gains the new ones.
    """
    path = tmp_path / "old.db"
    raw = sqlite3.connect(str(path))
    raw.executescript(
        """
        CREATE TABLE swarms (
            swarm_id TEXT PRIMARY KEY, parent_session TEXT NOT NULL,
            parent_turn TEXT NOT NULL, created_ts REAL NOT NULL
        );
        CREATE TABLE messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT, swarm_id TEXT NOT NULL,
            sender TEXT NOT NULL, sender_session TEXT NOT NULL DEFAULT '',
            sender_role TEXT, kind TEXT NOT NULL, subject TEXT NOT NULL DEFAULT '',
            body TEXT NOT NULL, to_child TEXT, ts REAL NOT NULL
        );
        CREATE TABLE slots (
            swarm_id TEXT NOT NULL, slot_id INTEGER PRIMARY KEY AUTOINCREMENT,
            role TEXT NOT NULL DEFAULT '', goal TEXT NOT NULL DEFAULT '',
            brief TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'pending',
            child_session TEXT, created_ts REAL NOT NULL, claimed_ts REAL
        );
        INSERT INTO swarms VALUES('old', 'chat-old', 'turn-1', 1.0);
        INSERT INTO slots(swarm_id, role, created_ts) VALUES('old', 'backend', 1.0);
        INSERT INTO messages(swarm_id, sender, kind, body, ts)
            VALUES('old', 'backend', 'progress', 'legacy mail', 1.0);
        """
    )
    raw.commit()
    raw.close()

    bus, conn = _bus(tmp_path, "old.db")
    try:
        slot_cols = {r["name"] for r in conn.execute("PRAGMA table_info(slots)")}
        assert {"kind", "outputs", "gate", "attempt", "lane_key", "started_ts", "ended_ts"} <= slot_cols
        msg_cols = {r["name"] for r in conn.execute("PRAGMA table_info(messages)")}
        assert "trail_seq" in msg_cols
        swarm_cols = {r["name"] for r in conn.execute("PRAGMA table_info(swarms)")}
        assert {"template", "goal", "acceptance", "max_members"} <= swarm_cols
        claim_cols = {r["name"] for r in conn.execute("PRAGMA table_info(claims)")}
        assert {"lease_gen", "heartbeat_ts", "trail_seq"} <= claim_cols

        # The old rows are still there and still readable.
        row = conn.execute("SELECT kind, attempt FROM slots WHERE swarm_id='old'").fetchone()
        assert (row["kind"], row["attempt"]) == ("lane", 1)
        assert conn.execute("SELECT COUNT(*) FROM messages WHERE swarm_id='old'").fetchone()[0] == 1

        # New writes get a timeline position; the legacy row simply has none.
        bus.post(conn, "old", "backend", "leaf", "progress", "new", "after the migration")
        assert bus.trail_head(conn, "old") >= 1
    finally:
        conn.close()
