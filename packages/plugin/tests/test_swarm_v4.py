"""swarm-bus v4 contracts: the audit fixes.

One test per defect, each one red before its fix and green after:
WAL open race, wake scope, retire/wake authority, the worker fence, schema
truth, read-only status, budget arithmetic, slot lifecycle, one coordinator,
failure grace, room ownership, claim release on retire, sweep precision,
bounded payloads, and the handler-edge coercions.

Topology under test (owner decision): primary (chat, silent) → coordinator →
workers. 1 coordinator + 5 workers = 6 children.
"""

from __future__ import annotations

import json
import threading
import time

import pytest

from _kit import load as _load


def _wire(tmp_path, monkeypatch):
    tools = _load("tools")
    monkeypatch.setattr(tools, "_db_path", lambda: str(tmp_path / "t.db"))
    init = _load("__init__")
    init._REARM.clear()
    return tools, init


@pytest.fixture()
def bus():
    return _load("bus")


@pytest.fixture()
def conn(bus):
    c = bus.connect(":memory:")
    yield c
    c.close()


def _room(tmp_path):
    return _load("bus").connect(str(tmp_path / "t.db"))


def _spawn(init, parent: str, child: str, role: str, goal: str = "work", subagent: str = "sa"):
    init._on_subagent_start(
        parent_session_id=parent,
        parent_turn_id=f"{parent}:t",
        child_session_id=child,
        child_subagent_id=f"{subagent}-{child[-4:]}",
        child_role=role,
        child_goal=goal,
    )


def _state(tmp_path, session: str) -> str:
    conn = _room(tmp_path)
    try:
        row = conn.execute(
            "SELECT state FROM roster WHERE child_session=?", (session,)
        ).fetchone()
        return row["state"] if row else ""
    finally:
        conn.close()


def _wave(tmp_path, monkeypatch):
    """primary → coordinator → two workers (the owner's topology)."""
    tools, init = _wire(tmp_path, monkeypatch)
    parent, coord = "sess-primary-v4", "sess-coord-v4"
    backend, tester = "sess-backend-v4", "sess-tester-v4"
    init._ensure_room(parent)
    assert json.loads(
        tools.hive_register(
            {"role": "coordinator", "name": "lead", "goal": "plan and close the wave"},
            session_id=parent,
        )
    )["ok"] is True
    _spawn(init, parent, coord, "lead")
    for lane, session, goal in (
        ("backend", backend, "build the endpoint"),
        ("tester", tester, "prove it works"),
    ):
        assert json.loads(
            tools.hive_register(
                {"role": "worker", "name": lane, "goal": goal}, session_id=coord
            )
        )["ok"] is True
        _spawn(init, coord, session, lane)
    return tools, init, parent, coord, backend, tester


# ── 1. connect(): the WAL/schema/migration switch happens once, not per open ──


def test_connect_prepares_the_file_once_and_never_races(tmp_path):
    """8 threads opening the same fresh path must not fight over the WAL switch."""
    bus = _load("bus")
    path = str(tmp_path / "race.db")
    errors: list[str] = []
    barrier = threading.Barrier(8)

    def worker(n: int) -> None:
        barrier.wait()
        for round_no in range(5):
            try:
                conn = bus.connect(path)
                try:
                    conn.execute("SELECT COUNT(*) AS n FROM roster").fetchone()
                    conn.execute(
                        "INSERT OR IGNORE INTO swarms(swarm_id, parent_session, parent_turn,"
                        " created_ts) VALUES(?, ?, '', ?)",
                        (f"t{n}-{round_no}", f"parent-{n}-{round_no}", time.time()),
                    )
                    conn.commit()
                finally:
                    conn.close()
            except Exception as exc:  # noqa: BLE001 — the point is what leaked
                errors.append(f"{n}/{round_no}: {exc}")

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []


def test_roster_session_lookup_is_indexed(conn, bus):
    """``WHERE child_session=?`` is an index seek, not a table scan."""
    plan = conn.execute(
        "EXPLAIN QUERY PLAN SELECT swarm_id FROM roster WHERE child_session=?", ("s1",)
    ).fetchall()
    detail = " ".join(row["detail"] for row in plan)
    assert "idx_roster_child" in detail, detail
    assert "SCAN roster" not in detail, detail


# ── 2. wake scope: the primary hears its coordinator, nobody else ────────────


def test_primary_is_woken_only_by_its_coordinator(tmp_path, monkeypatch):
    tools, init, parent, coord, backend, tester = _wave(tmp_path, monkeypatch)

    # a worker cannot even address the primary: escalation goes up
    blocked = json.loads(
        tools.hive_post(
            {"kind": "task_done", "subject": "backend done", "body": "x", "to": "primary"},
            session_id=backend,
        )
    )
    assert blocked["ok"] is False
    assert "worker does not address the primary" in blocked["error"]
    assert "coordinator" in blocked["error"]

    # nothing a worker says reaches the chat, however it is addressed
    tools.hive_post({"kind": "task_done", "subject": "loud", "body": "x"}, session_id=tester)
    assert init._on_pre_llm_call(session_id=parent) is None

    # the coordinator's completion is what wakes it
    assert json.loads(
        tools.hive_post(
            {"kind": "task_done", "subject": "wave closed", "body": "landed", "to": "primary"},
            session_id=coord,
        )
    )["ok"] is True
    line = init._on_pre_llm_call(session_id=parent)["context"]
    assert "wave closed" in line and "1 unread" in line

    # and the tool-result notice says whose mail it is
    notice = init._on_transform_tool_result(
        tool_name="terminal", args={}, result="ok", session_id=parent, status="ok"
    )
    assert notice is not None and "from your coordinator" in notice


# ── 3. retire/wake authority matrix ─────────────────────────────────────────


def test_retire_and_wake_follow_the_rank_matrix(tmp_path, monkeypatch):
    tools, init, parent, coord, backend, tester = _wave(tmp_path, monkeypatch)
    sibling = tester

    # worker → anybody: refused, and nothing changed
    for target in (coord, parent, sibling):
        out = json.loads(tools.hive_retire({"member": target}, session_id=backend))
        assert out["ok"] is False, target
    assert _state(tmp_path, coord) == "active"
    assert _state(tmp_path, sibling) == "active"
    assert "worker cannot retire" in json.loads(
        tools.hive_retire({"member": "tester"}, session_id=backend)
    )["error"]

    # worker → wake anybody: refused too
    assert json.loads(tools.hive_wake({"member": "tester"}, session_id=backend))["ok"] is False

    # coordinator → its workers: allowed
    assert json.loads(tools.hive_retire({"member": "tester"}, session_id=coord))["ok"] is True
    assert _state(tmp_path, sibling) == "retired"
    # coordinator → the primary: refused (the chat is not its to manage)
    assert json.loads(tools.hive_retire({"member": "primary"}, session_id=coord))["ok"] is False

    # primary → anyone: allowed
    assert json.loads(tools.hive_retire({"member": "lead"}, session_id=parent))["ok"] is True
    assert _state(tmp_path, coord) == "retired"


# ── 4. the worker fence: no primary, no registration ────────────────────────


def test_a_worker_broadcast_never_reaches_the_primary(tmp_path, monkeypatch):
    tools, init, parent, coord, backend, tester = _wave(tmp_path, monkeypatch)
    before = json.loads(tools.hive_inbox({}, session_id=parent))["count"]

    # no 'to' at all: the old code treated this as a room-wide broadcast
    out = json.loads(
        tools.hive_post({"kind": "finding", "subject": "fyi", "body": "no target"}, session_id=backend)
    )
    assert out["ok"] is True
    assert out["to"] is None and out["to_label"] == "your coordinator and the other workers"
    assert parent not in out["to_sessions"]
    assert set(out["to_sessions"]) == {coord, tester}
    assert json.loads(tools.hive_inbox({}, session_id=parent))["count"] == before
    assert json.loads(tools.hive_inbox({}, session_id=tester))["count"] == 1
    json.loads(tools.hive_inbox({}, session_id=tester))

    # 'all' is the same fence
    every = json.loads(
        tools.hive_post({"kind": "progress", "body": "halfway", "to": "all"}, session_id=backend)
    )
    assert every["ok"] is True and parent not in every["to_sessions"]
    assert json.loads(tools.hive_inbox({}, session_id=parent))["count"] == before

    # a worker registers nobody
    refused = json.loads(
        tools.hive_register({"role": "worker", "goal": "nested"}, session_id=backend)
    )
    assert refused["ok"] is False and "delegation depth is 2" in refused["error"]


# ── 5. schemas describe what the code does ──────────────────────────────────


def test_schemas_describe_the_implemented_topology():
    schemas = _load("schemas")
    post = schemas.SWARM_POST["description"]
    register = schemas.SWARM_REGISTER["description"]

    assert "worker" in post and "never the primary" in post
    assert "every member is a peer of every other" not in post
    # the register rule: primary → coordinator/specialist, coordinator → worker
    assert "coordinator" in register and "worker" in register
    assert "specialist is refused" not in register
    assert "the coordinator registers workers" in register
    # the enum carries the worker rank
    assert "worker" in schemas.SWARM_REGISTER["parameters"]["properties"]["role"]["enum"]
    # and the budget is published as 1 + 5
    assert "6-child" in schemas.SWARM_STATUS["description"]


# ── 6. a read must not delete rows ──────────────────────────────────────────


def test_status_read_does_not_delete_expired_claims(tmp_path):
    bus = _load("bus")
    conn = _room(tmp_path)
    try:
        swarm = bus.ensure_swarm(conn, "p-claims", "t")
        assert bus.claim(conn, swarm, "Handler.java", "lead aaaa1111", 600)["ok"] is True
        conn.execute("UPDATE claims SET expires_ts=? WHERE swarm_id=?", (0.0, swarm))
        conn.commit()

        st = bus.status(conn, swarm)  # default: read-only
        assert st["claims"] == []  # expired rows are filtered out of the answer
        rows = conn.execute(
            "SELECT COUNT(*) AS n FROM claims WHERE swarm_id=?", (swarm,)
        ).fetchone()["n"]
        assert rows == 1  # but the row itself was not deleted by a reader

        # the write path still sweeps
        bus.status(conn, swarm, sweep_claims=True)
        assert (
            conn.execute("SELECT COUNT(*) AS n FROM claims WHERE swarm_id=?", (swarm,)).fetchone()[
                "n"
            ]
            == 0
        )
    finally:
        conn.close()


# ── 7. budget arithmetic counts planned slots ───────────────────────────────


def test_budget_counts_pending_slots(tmp_path, monkeypatch):
    tools, init = _wire(tmp_path, monkeypatch)
    parent, coord = "sess-budget-p", "sess-budget-c"
    init._ensure_room(parent)
    tools.hive_register({"role": "coordinator", "goal": "run"}, session_id=parent)
    _spawn(init, parent, coord, "lead")
    for lane in ("a", "b", "c", "d", "e"):
        assert json.loads(
            tools.hive_register({"role": "worker", "name": lane, "goal": lane}, session_id=coord)
        )["ok"] is True

    bud = json.loads(tools.hive_status({}, session_id=parent))["budget"]
    assert bud["children_max"] == 6
    assert bud["active"] == 1 and bud["pending"] == 5
    assert bud["free"] == 0  # 3 live + 5 planned is where the old code said 2
    assert bud["active"] + bud["pending"] + bud["free"] == bud["children_max"]

    # full is full: no sixth plan and no seventh child
    over = json.loads(
        tools.hive_register({"role": "worker", "name": "f", "goal": "f"}, session_id=coord)
    )
    assert over["ok"] is False and "no free child slot" in over["error"]


# ── 8. a pending slot can be cancelled and ages out ─────────────────────────


def test_pending_slot_can_be_cancelled_and_ages_out(tmp_path, monkeypatch):
    tools, init = _wire(tmp_path, monkeypatch)
    bus = _load("bus")
    parent = "sess-slot-life"
    init._ensure_room(parent)

    first = json.loads(
        tools.hive_register({"role": "coordinator", "goal": "run"}, session_id=parent)
    )
    assert first["ok"] is True
    # a held-but-unspawned coordinator slot blocks the room: nothing can cancel it
    assert json.loads(
        tools.hive_register({"role": "coordinator", "goal": "again"}, session_id=parent)
    )["ok"] is False

    cancelled = json.loads(
        tools.hive_retire({"member": f"slot:{first['slot_id']}", "reason": "never spawned"}, session_id=parent)
    )
    assert cancelled["ok"] is True and cancelled["cancelled"] is True
    assert cancelled["status"] == "departed"
    # the room is usable again: a coordinator can be planned
    assert json.loads(
        tools.hive_register({"role": "coordinator", "goal": "run for real"}, session_id=parent)
    )["ok"] is True

    # and an abandoned plan ages out on its own
    conn = _room(tmp_path)
    try:
        swarm = bus.ensure_swarm(conn, parent)
        stale = bus.register_slot(conn, swarm, "docs", "write it", "", "specialist")
        bus.sweep_lifecycle(conn, swarm, now=time.time() + bus.PENDING_SLOT_TTL + 5)
        row = conn.execute(
            "SELECT status FROM slots WHERE slot_id=?", (stale["slot_id"],)
        ).fetchone()
        assert row["status"] == "departed"
    finally:
        conn.close()
    # an active slot is not a stale plan: retire the member, not the plan
    lead = json.loads(tools.hive_members({}, session_id=parent))["slots"]
    active = [s for s in lead if s["status"] == "active"]
    assert active == [] or all(s["role"] != "docs" for s in active)


# ── 9. one coordinator, and the tree agrees with the election ───────────────


def test_a_second_coordinator_is_downgraded_and_the_tree_uses_the_elected_one(
    tmp_path, monkeypatch
):
    tools, init, parent, coord, backend, tester = _wave(tmp_path, monkeypatch)

    # the host stamps 'coordinator' on a child with no slot: the room decides
    late = "sess-late-coord"
    _spawn(init, parent, late, "coordinator")
    members = {m["session"]: m for m in json.loads(tools.hive_members({}, session_id=parent))["members"]}
    assert members[late]["role_kind"] == "specialist"
    assert members[coord]["role_kind"] == "coordinator"

    # even if two coordinator rows exist, tree and election name ONE session
    conn = _room(tmp_path)
    try:
        bus = _load("bus")
        swarm = bus.ensure_swarm(conn, parent)
        bus.register_child(
            conn, swarm, "sess-forced-coord", "sa-x", "lead2", "g", "coordinator", parent
        )
        elected = bus.coordinator_session(conn, swarm)
        st = bus.status(conn, swarm)
        assert st["tree"]["coordinator"]["session"] == elected == coord
    finally:
        conn.close()


# ── 10. a failed child keeps its slot ──────────────────────────────────────


def test_a_failed_child_stays_idle_and_wakeable(tmp_path, monkeypatch):
    tools, init, parent, coord, backend, tester = _wave(tmp_path, monkeypatch)

    init._on_subagent_stop(parent_session_id=coord, child_session_id=backend, child_status="failed")
    assert _state(tmp_path, backend) == "idle"
    members = {
        m["session"]: m for m in json.loads(tools.hive_members({}, session_id=parent))["members"]
    }
    assert members[backend]["state"] == "idle"
    assert members[backend]["wakeable"] is True
    assert members[backend]["status_raw"] == "failed"

    init._on_subagent_stop(parent_session_id=coord, child_session_id=tester, child_status="interrupted")
    assert _state(tmp_path, tester) == "idle"

    # a pass is a normal departure too, and the host word is kept
    init._on_subagent_stop(parent_session_id=coord, child_session_id=tester, child_status="passed")
    assert _state(tmp_path, tester) == "idle"
    assert json.loads(tools.hive_members({}, session_id=parent))["counts"]["retired"] == 0

    # the grace window is what finally releases a failed slot
    conn = _room(tmp_path)
    try:
        bus = _load("bus")
        swarm = bus.ensure_swarm(conn, parent)
        conn.execute(
            "UPDATE roster SET status='failed' WHERE swarm_id=? AND child_session=?",
            (swarm, backend),
        )
        conn.commit()
        bus.sweep_lifecycle(conn, swarm, now=time.time() + bus.FAILED_GRACE_SECONDS + 5)
    finally:
        conn.close()
    assert _state(tmp_path, backend) == "retired"


# ── 11. an unknown session owns nothing ────────────────────────────────────


def test_an_unknown_session_opens_only_its_own_room(tmp_path, monkeypatch):
    """v4: registering a coordinator bootstraps the caller's OWN room.

    Opening a room is not a way into another one. The stranger gets a room
    keyed by its own session, holding only its own planned coordinator slot —
    no roster row, no membership, nothing of anybody else's — and its first
    read of a room that belongs to someone else is still refused.
    """
    tools, init = _wire(tmp_path, monkeypatch)
    bus = _load("bus")

    out = json.loads(
        tools.hive_register({"role": "coordinator", "goal": "bootstrap"}, session_id="sess-stranger")
    )
    assert out["ok"] is True
    assert out["swarm_id"] == "sess-stranger"
    assert out["you_are"] == "coordinator"
    assert out["slot_id"] and out["delegate_context"]
    conn = _room(tmp_path)
    try:
        assert bus.latest_swarm_for_parent(conn, "sess-stranger") == "sess-stranger"
        # a planned slot is not a member: the room has no roster row for it
        assert bus.swarm_of_child(conn, "sess-stranger") is None
        assert bus.roster(conn, "sess-stranger") == []
    finally:
        conn.close()

    # an existing room is not readable by an unrelated session
    tools, init, parent, coord, backend, tester = _wave(tmp_path, monkeypatch)
    peek = json.loads(tools.hive_status({"ref": parent}, session_id="sess-stranger"))
    assert peek["ok"] is False and "not yours" in peek["error"]
    # its own parent and its members still can
    assert json.loads(tools.hive_status({"ref": parent}, session_id=parent))["ok"] is True
    assert json.loads(tools.hive_status({"ref": parent}, session_id=backend))["ok"] is True


# ── 12. retiring a lane releases its claims at once ─────────────────────────


def test_retiring_a_lane_releases_its_claims(tmp_path, monkeypatch):
    tools, init, parent, coord, backend, tester = _wave(tmp_path, monkeypatch)
    assert json.loads(
        tools.hive_claim({"action": "claim", "item": "Handler.java", "ttl": 3600}, session_id=backend)
    )["ok"] is True
    assert json.loads(tools.hive_claim({"action": "list"}, session_id=coord))["claims"]
    # a sibling cannot take it while it is held
    assert json.loads(
        tools.hive_claim({"action": "claim", "item": "Handler.java"}, session_id=tester)
    )["ok"] is False

    assert json.loads(tools.hive_retire({"member": "backend"}, session_id=parent))["ok"] is True

    conn = _room(tmp_path)
    try:
        bus = _load("bus")
        swarm = bus.ensure_swarm(conn, parent)
        assert bus.open_claims(conn, swarm) == []
        left = conn.execute(
            "SELECT COUNT(*) AS n FROM claims WHERE swarm_id=?", (swarm,)
        ).fetchone()["n"]
        assert left == 0  # deleted with the retirement, not merely expired later
    finally:
        conn.close()
    # the slot is free for the sibling straight away
    assert json.loads(
        tools.hive_claim({"action": "claim", "item": "Handler.java"}, session_id=tester)
    )["ok"] is True


# ── 13. the sweep never declares a working lane asleep ─────────────────────


def test_the_sweep_never_sleeps_an_active_member(tmp_path, monkeypatch):
    tools, init, parent, coord, backend, tester = _wave(tmp_path, monkeypatch)
    conn = _room(tmp_path)
    try:
        swarm = _load("bus").ensure_swarm(conn, parent)
        # every member has been quiet for an hour, but two are still executing
        conn.execute("UPDATE roster SET last_seen_ts=? WHERE swarm_id=?", (0.0, swarm))
        conn.commit()
        _load("bus").sweep_lifecycle(conn, swarm, now=time.time() + 3600)
    finally:
        conn.close()
    assert _state(tmp_path, backend) == "active"
    assert _state(tmp_path, tester) == "active"

    # an idle member does nap, and a wake puts it back to work
    assert json.loads(tools.hive_retire({"member": "tester"}, session_id=parent))["ok"] is True
    assert json.loads(
        tools.hive_post({"kind": "task_done", "body": "done", "to": "coordinator"}, session_id=backend)
    )["ok"] is True
    assert _state(tmp_path, backend) == "idle"
    out = json.loads(
        tools.hive_wake({"member": "backend", "message": "one more file"}, session_id=coord)
    )
    assert out["ok"] is True and out["state"] == "active"
    assert _state(tmp_path, backend) == "active"


# ── 14. status is bounded ───────────────────────────────────────────────────


def test_status_payload_is_bounded(tmp_path, monkeypatch):
    _, init = _wire(tmp_path, monkeypatch)
    parent = "sess-big-room"
    init._ensure_room(parent)
    conn = _room(tmp_path)
    try:
        bus = _load("bus")
        swarm = bus.ensure_swarm(conn, parent)
        for i in range(306):
            bus.register_slot(conn, swarm, f"lane-{i}", f"goal {i}", "b" * 200)
        for i in range(40):
            bus.note_set(conn, swarm, f"note-{i}", "v" * 200, "x")
        st = bus.status(conn, swarm)
    finally:
        conn.close()
    assert st["slots_total"] == 306
    assert len(st["slots"]) == 20
    assert st["slots_truncated"] == 286
    assert len(st["notes"]) == 20 and st["notes_total"] == 40
    assert all(s["status"] == "pending" for s in st["slots"])
    assert len(json.dumps(st)) < 60_000


# ── handler edge: caller label, coercion, no paths in errors ───────────────


def test_retire_posts_as_the_caller_and_coerces_arguments(tmp_path, monkeypatch):
    tools, init, parent, coord, backend, tester = _wave(tmp_path, monkeypatch)

    # body=123 is text, not an internal error
    numeric = json.loads(tools.hive_post({"kind": "finding", "body": 123}, session_id=backend))
    assert numeric["ok"] is True
    # to=[...] names the offending field instead of blaming the bus
    bad = json.loads(
        tools.hive_post({"kind": "finding", "body": "x", "to": ["all"]}, session_id=backend)
    )
    assert bad["ok"] is False and "to" in bad["error"] and "list" in bad["error"]
    assert "internal bus error" not in bad["error"]

    # the retirement note is written by the caller, not silently as the primary
    assert json.loads(tools.hive_retire({"member": "tester"}, session_id=coord))["ok"] is True
    conn = _room(tmp_path)
    try:
        row = conn.execute(
            "SELECT sender, sender_session FROM messages WHERE swarm_id=? AND kind='progress'"
            " ORDER BY id DESC LIMIT 1",
            (parent,),
        ).fetchone()
    finally:
        conn.close()
    assert row["sender"].startswith("lead ")
    assert row["sender_session"] == coord


def test_errors_do_not_leak_the_database_path(tmp_path, monkeypatch):
    tools = _load("tools")
    db = tmp_path / "t.db"
    monkeypatch.setattr(tools, "_db_path", lambda: str(db))

    def boom(path):
        raise RuntimeError(f"unable to open database file: {path}")

    monkeypatch.setattr(tools._bus, "connect", boom)
    out = json.loads(tools.hive_inbox({}, session_id="sess-x"))
    assert out["ok"] is False and "bus unavailable" in out["error"]
    assert str(db) not in out["error"]
    assert "<bus-db>" in out["error"]
