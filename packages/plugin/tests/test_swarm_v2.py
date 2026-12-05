"""swarm-bus v2 contracts: wake-ups, coordinator addressing, spawn slots,
compaction survival, and the loopback board server's JSON.

Run from the plugin package root:
  python -m pytest tests -q
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request

import pytest

from _kit import load as _load


@pytest.fixture()
def bus():
    return _load("bus")


@pytest.fixture()
def conn(bus):
    c = bus.connect(":memory:")
    yield c
    c.close()


def _wire(tmp_path, monkeypatch):
    """Point the plugin at a throwaway database and reset hook-local state."""
    tools = _load("tools")
    monkeypatch.setattr(tools, "_db_path", lambda: str(tmp_path / "t.db"))
    init = _load("__init__")
    init._REARM.clear()
    return tools, init


def _open(init, tmp_path):
    return init._open()


def _room(bus, tmp_path):
    c = bus.connect(str(tmp_path / "t.db"))
    return c


# ── unread counting + preview ───────────────────────────────────────────────


def test_unread_preview_counts_and_oldest_decision(conn, bus):
    swarm = bus.ensure_swarm(conn, "psess", "t")
    bus.register_child(conn, swarm, "child-a", "", "reader", "")
    bus.post(conn, swarm, "x", "", "need_decision", "First decision", "d1", None,
             sender_session="s-x")
    bus.post(conn, swarm, "x", "", "finding", "Filler", "f", None, sender_session="s-x")
    bus.post(conn, swarm, "x", "", "need_decision", "Second decision", "d2", None,
             sender_session="s-x")
    bus.post(conn, swarm, "x", "", "task_done", "Done", "ok", None, sender_session="s-x")

    preview = bus.unread_preview(conn, swarm, "child-a")
    assert preview["unread"] == 4
    assert preview["needs_decision"] == 2
    # the OLDEST pending decision leads the notice, not the newest
    assert preview["oldest_decision"]["subject"] == "First decision"
    assert preview["oldest_unread"]["subject"] == "First decision"
    assert len(preview["sample"]) == 3  # PREVIEW_SAMPLE, capped
    # read-only: the cursor did not move
    assert bus.unread_count(conn, swarm, "child-a") == 4


def test_unread_preview_trims_body_and_samples(conn, bus):
    swarm = bus.ensure_swarm(conn, "psess", "t")
    bus.register_child(conn, swarm, "child-a", "", "", "")
    bus.post(conn, swarm, "x", "", "finding", "", "word " * 200, None, sender_session="s-x")
    preview = bus.unread_preview(conn, swarm, "child-a", sample=1)
    assert len(preview["sample"]) == 1
    assert len(preview["oldest_unread"]["body"]) <= bus.PREVIEW_BODY_CHARS


def test_unread_map_and_coordinator_cursor(conn, bus):
    swarm = bus.ensure_swarm(conn, "psess", "t")
    # the coordinator owns a cursor from room creation: no phantom backlog
    assert bus.cursor_map(conn, swarm) == {"psess": 0}
    bus.register_child(conn, swarm, "child-a", "", "", "")
    bus.post(conn, swarm, "x", "", "finding", "S", "b", None, sender_session="s-x")
    counts = bus.unread_map(conn, swarm)
    assert counts["child-a"] == 1
    assert counts["psess"] == 1  # broadcast reaches the coordinator too
    # reading as the child leaves the coordinator's count alone
    bus.inbox(conn, swarm, "child-a")
    assert bus.unread_map(conn, swarm)["psess"] == 1
    assert bus.unread_map(conn, swarm)["child-a"] == 0


def test_wake_line_is_one_compact_readonly_line(tmp_path, monkeypatch):
    tools, init = _wire(tmp_path, monkeypatch)
    parent, child = "sess-parent", "sess-java-1"
    init._on_subagent_start(
        parent_session_id=parent, parent_turn_id="t", child_session_id=child,
        child_subagent_id="sa", child_role="java-1", child_goal="fix it",
    )
    posted = json.loads(
        tools.hive_post(
            {"kind": "need_decision", "subject": "Which collation?", "body": "utf8mb4 or cast"},
            session_id=child,
        )
    )
    assert posted["ok"] is True

    first = init._on_pre_llm_call(session_id=parent)
    assert first is not None
    line = first["context"]
    assert line.startswith(f"{init.DATA_PREFIX} 1 unread · 1 needs decision · ")
    assert f'#1 need_decision from java-1: "Which collation?"' in line
    assert "\n" not in line and len(line) <= init.WAKE_MAX_CHARS

    # nothing is marked read, so the line comes back — and now it says the wake
    # is a repeat instead of pretending it is the first one (the ledger)
    again = init._on_pre_llm_call(session_id=parent)["context"]
    assert again.startswith(line)
    assert "still unread (wake 2)" in again
    box = json.loads(tools.hive_inbox({}, session_id=parent))
    assert box["count"] == 1
    assert init._on_pre_llm_call(session_id=parent) is None


def test_wake_line_caps_at_300_and_quotes_once(tmp_path, monkeypatch):
    tools, init = _wire(tmp_path, monkeypatch)
    parent, child = "sess-p", "sess-c"
    init._on_subagent_start(
        parent_session_id=parent, parent_turn_id="t", child_session_id=child,
        child_subagent_id="sa", child_role="r", child_goal="g",
    )
    for i in range(12):
        tools.hive_post(
            {"kind": "need_decision", "subject": "S" * 140, "body": "B" * 1500},
            session_id=child,
        )
    line = init._on_pre_llm_call(session_id=parent)["context"]
    assert len(line) <= 300 and line.count('"') <= 2
    assert "12 unread" in line and "12 needs decision" in line


# ── addressing: primary and coordinator resolve by name ──────────────────────


def test_coordinator_aliases_resolve_to_the_parent(tmp_path, monkeypatch):
    tools, init = _wire(tmp_path, monkeypatch)
    parent, child = "sess-root-abc", "sess-child-xyz"
    init._on_subagent_start(
        parent_session_id=parent, parent_turn_id="t", child_session_id=child,
        child_subagent_id="sa", child_role="java-1", child_goal="work",
    )
    for alias in ("primary", "parent"):
        out = json.loads(
            tools.hive_post(
                {"kind": "need_decision", "subject": alias, "body": "decide", "to": alias},
                session_id=child,
            )
        )
        assert out["ok"] is True, out
        assert out["to"] == parent
        assert out["to_label"] == "primary"

    # the child never receives its own primary-addressed mail
    box = json.loads(tools.hive_inbox({}, session_id=child))
    assert box["count"] == 0
    # the primary does
    cbox = json.loads(tools.hive_inbox({}, session_id=parent))
    assert cbox["count"] == 2
    assert [m["subject"] for m in cbox["messages"]] == ["primary", "parent"]


def test_alias_never_resolves_to_a_child_with_a_matching_suffix(tmp_path, monkeypatch):
    """A child whose session ends with 'parent' must not steal coordinator mail."""
    tools, init = _wire(tmp_path, monkeypatch)
    parent, child = "sess-root", "child-session-parent"
    init._on_subagent_start(
        parent_session_id=parent, parent_turn_id="t", child_session_id=child,
        child_subagent_id="sa", child_role="r", child_goal="g",
    )
    out = json.loads(
        tools.hive_post(
            {"kind": "directive", "body": "x", "to": "parent"}, session_id=child
        )
    )
    assert out["to"] == "sess-root" and out["to_label"] == "primary"
    assert json.loads(tools.hive_inbox({}, session_id=child))["count"] == 0


def test_coordinator_mail_is_invisible_to_siblings(tmp_path, monkeypatch):
    tools, init = _wire(tmp_path, monkeypatch)
    parent, a, b = "sess-quiet", "child-aaaa-0001", "child-bbbb-0002"
    for sid in (a, b):
        init._on_subagent_start(
            parent_session_id=parent, parent_turn_id="t", child_session_id=sid,
            child_subagent_id="sa", child_role="r", child_goal="g",
        )
    out = json.loads(
        tools.hive_post(
            {"kind": "need_decision", "body": "pick one", "to": "primary"}, session_id=a
        )
    )
    assert out["ok"] is True and out["to"] == parent
    assert json.loads(tools.hive_inbox({}, session_id=b))["count"] == 0
    assert json.loads(tools.hive_inbox({}, session_id=parent))["count"] == 1


def test_suffix_still_reaches_one_child_and_unknown_refuses(tmp_path, monkeypatch):
    tools, init = _wire(tmp_path, monkeypatch)
    parent = "sess-p2"
    a, b = "child-aaaa-1111", "child-bbbb-2222"
    for sid in (a, b):
        init._on_subagent_start(
            parent_session_id=parent, parent_turn_id="t", child_session_id=sid,
            child_subagent_id="sa", child_role="", child_goal="g",
        )
    out = json.loads(
        tools.hive_post({"kind": "finding", "body": "hi", "to": "1111"}, session_id=parent)
    )
    assert out["to"] == a
    assert out["to_label"].startswith("lane-")  # a lane has a name now, not a suffix
    assert json.loads(tools.hive_inbox({}, session_id=a))["count"] == 1
    assert json.loads(tools.hive_inbox({}, session_id=b))["count"] == 0
    bad = json.loads(
        tools.hive_post({"kind": "finding", "body": "hi", "to": "zzzz"}, session_id=parent)
    )
    assert bad["ok"] is False and "coordinator" in bad["error"]
    # v3: a member that finished is idle, not gone — its slot is kept, so it
    # stays addressable (that is how a peer gets woken with more work)
    init._on_subagent_stop(parent_session_id=parent, child_session_id=a, child_status="completed")
    idle = json.loads(
        tools.hive_post({"kind": "finding", "body": "hi", "to": "1111"}, session_id=parent)
    )
    assert idle["ok"] is True
    # only an explicit retirement closes the door
    assert json.loads(tools.hive_retire({"member": a}, session_id=parent))["ok"] is True
    gone = json.loads(
        tools.hive_post({"kind": "finding", "body": "hi", "to": "1111"}, session_id=parent)
    )
    assert gone["ok"] is False and "retired" in gone["error"]


# ── board-driven spawn: slots ────────────────────────────────────────────────


def test_register_holds_a_slot_and_returns_delegate_context(tmp_path, monkeypatch):
    tools, init = _wire(tmp_path, monkeypatch)
    parent, child = "sess-plan", "sess-first"
    init._on_subagent_start(
        parent_session_id=parent, parent_turn_id="t", child_session_id=child,
        child_subagent_id="sa", child_role="", child_goal="bootstrap",
    )
    out = json.loads(
        tools.hive_register(
            {"role": "java-1", "goal": "fix the handler", "brief": "touch only Handler.java"},
            session_id=parent,
        )
    )
    assert out["ok"] is True
    assert out["status"] == "pending" and out["role"] == "java-1"
    block = out["delegate_context"]
    assert "java-1" in block and "fix the handler" in block
    assert "hive_status()" in block and "task_done" in block and "Handler.java" in block
    assert "delegate_task" in out["note"]

    # the plan is visible but nothing was spawned
    members = json.loads(tools.hive_members({}, session_id=parent))
    assert members["counts"]["pending"] == 1
    assert members["pending"][0]["role"] == "java-1"
    # the combined roster carries the planned lane as a pending member
    assert {r["status"] for r in members["roster"]} <= {"pending", "active", "done", "departed"}
    assert [r["role"] for r in members["roster"] if r["status"] == "pending"] == ["java-1"]
    status = json.loads(tools.hive_status({}, session_id=parent))
    assert status["members_pending"] == 1 and len(status["slots"]) == 1


def test_arriving_child_claims_its_role_slot_then_oldest_pending(tmp_path, monkeypatch):
    tools, init = _wire(tmp_path, monkeypatch)
    parent = "sess-slot"
    # bootstrap room with one throwaway child
    init._on_subagent_start(
        parent_session_id=parent, parent_turn_id="t", child_session_id="sess-boot",
        child_subagent_id="sa", child_role="boot", child_goal="open the room",
    )
    for role in ("java-1", "tester"):
        assert json.loads(
            tools.hive_register({"role": role, "goal": f"{role} work"}, session_id=parent)
        )["ok"] is True

    # a child that starts as "tester" takes the tester slot, not the first one
    init._on_subagent_start(
        parent_session_id=parent, parent_turn_id="t", child_session_id="sess-t",
        child_subagent_id="sa", child_role="Tester", child_goal="",
    )
    members = json.loads(tools.hive_members({}, session_id=parent))
    by_role = {m["role"]: m for m in members["members"]}
    assert by_role["tester"]["session"] == "sess-t"
    assert by_role["tester"]["status"] == "active"
    # goal came from the slot because the child was spawned without one
    assert by_role["tester"]["goal"] == "tester work"
    assert members["counts"]["pending"] == 1

    # a child with no matching role takes the oldest pending slot
    init._on_subagent_start(
        parent_session_id=parent, parent_turn_id="t", child_session_id="sess-x",
        child_subagent_id="sa", child_role="something-else", child_goal="",
    )
    members = json.loads(tools.hive_members({}, session_id=parent))
    slots = {s["role"]: s for s in members["slots"]}
    assert slots["java-1"]["status"] == "active"
    assert slots["java-1"]["child_session"] == "sess-x"
    assert members["counts"]["pending"] == 0

    # a third child beyond the plan still joins the room, unplanned
    init._on_subagent_start(
        parent_session_id=parent, parent_turn_id="t", child_session_id="sess-extra",
        child_subagent_id="sa", child_role="extra", child_goal="help",
    )
    members = json.loads(tools.hive_members({}, session_id=parent))
    roles = sorted(m["role"] for m in members["members"])
    assert roles == ["boot", "extra", "something-else", "tester"]
    # ...and departure closes the slot it held
    init._on_subagent_stop(
        parent_session_id=parent, child_session_id="sess-t", child_status="completed"
    )
    members = json.loads(tools.hive_members({}, session_id=parent))
    assert {s["role"]: s["status"] for s in members["slots"]}["tester"] == "done"
    assert {m["role"]: m["status"] for m in members["members"]}["tester"] == "done"


def test_register_requires_role_and_goal(tmp_path, monkeypatch):
    tools, init = _wire(tmp_path, monkeypatch)
    assert json.loads(tools.hive_register({"role": ""}, session_id="sess-r"))["ok"] is False
    assert json.loads(tools.hive_register({"role": "a"}, session_id="sess-r"))["ok"] is False
    assert json.loads(tools.hive_register({"role": "a", "goal": "b"}, session_id=""))["ok"] is False
    # a session that owns no room is refused, and told how a room comes to be
    stranger = json.loads(tools.hive_register({"role": "a", "goal": "b"}, session_id="sess-new"))
    assert stranger["ok"] is False
    assert "no swarm room" in stranger["error"] and "delegate_task" in stranger["error"]
    bus = _load("bus")
    conn = bus.connect(str(tmp_path / "t.db"))
    try:
        assert bus.latest_swarm_for_parent(conn, "sess-new") is None  # nothing was opened
        # the owner's /swarm action opens the room; then planning works
        assert init._ensure_room("sess-new") is True
        first = json.loads(tools.hive_register({"role": "a", "goal": "b"}, session_id="sess-new"))
        assert first["ok"] is True and first["swarm_id"] == "sess-new"
        assert bus.latest_swarm_for_parent(conn, "sess-new") == "sess-new"
    finally:
        conn.close()


# ── hooks: no swarm means no-op, and never raise ─────────────────────────────


def test_hooks_are_noops_without_a_swarm(tmp_path, monkeypatch):
    tools, init = _wire(tmp_path, monkeypatch)
    assert init._on_pre_llm_call(session_id="ghost-session") is None
    assert init._on_post_compaction(session_id="ghost-session") is None
    assert init._on_pre_llm_call(session_id="ghost-session") is None
    # empty identifiers are ignored before any I/O
    assert init._on_pre_llm_call(session_id="") is None
    assert init._on_post_compaction() is None
    assert init._on_transform_tool_result(
        tool_name="terminal", args={}, result="ok", session_id="ghost-session", status="ok"
    ) is None
    init._on_subagent_start(parent_session_id="", child_session_id="")
    init._on_subagent_stop(child_session_id="")


def test_hooks_never_raise_on_a_broken_store(tmp_path, monkeypatch):
    tools, init = _wire(tmp_path, monkeypatch)
    monkeypatch.setattr(tools, "_db_path", lambda: str(tmp_path))  # a directory, not a db
    assert init._on_pre_llm_call(session_id="sess") is None
    assert init._on_post_compaction(session_id="sess") is None
    init._on_subagent_start(
        parent_session_id="sess", child_session_id="child", child_role="r", child_goal="g"
    )
    assert init._on_pre_llm_call(session_id="sess") is None


# ── compaction survival ─────────────────────────────────────────────────────


def test_compaction_reinjects_room_role_unread_and_claims(tmp_path, monkeypatch):
    tools, init = _wire(tmp_path, monkeypatch)
    parent, child = "sess-coord-9f3c1a02", "sess-java-1"
    init._on_subagent_start(
        parent_session_id=parent, parent_turn_id="t", child_session_id=child,
        child_subagent_id="sa", child_role="java-1", child_goal="fix",
    )
    tools.hive_claim({"action": "claim", "item": "Handler.java", "ttl": 600}, session_id=child)
    tools.hive_post(
        {"kind": "need_decision", "subject": "Cast or collation?", "body": "which"},
        session_id=child,
    )
    assert init._on_pre_llm_call(session_id=parent)["context"].startswith(f"{init.DATA_PREFIX} 1 unread")

    # compaction commits: nothing is emitted by the observer, the next turn is
    assert init._on_post_compaction(
        session_id=parent, old_session_id="", kind="summarize", reason="manual",
        before_tokens=10, after_tokens=5, messages_removed=5,
    ) is None

    line = init._on_pre_llm_call(session_id=parent)["context"]
    assert "room f3c1a02" in line or "room 9f3c1a02" in line
    assert "you are primary" in line
    assert "1 unread" in line and "1 needs decision" in line
    assert "claims: Handler.java" in line
    assert len(line) <= init.WAKE_MAX_CHARS

    # one shot: the following turn is the plain unread line again
    after = init._on_pre_llm_call(session_id=parent)["context"]
    assert "you are coordinator" not in after and after.startswith(f"{init.DATA_PREFIX} 1 unread")


def test_compaction_line_when_caught_up_still_names_the_room(tmp_path, monkeypatch):
    """With zero unread the plain line is a no-op — after a compaction it is not."""
    tools, init = _wire(tmp_path, monkeypatch)
    parent, child = "sess-caught-up-room", "sess-child"
    init._on_subagent_start(
        parent_session_id=parent, parent_turn_id="t", child_session_id=child,
        child_subagent_id="sa", child_role="lua-2", child_goal="g",
    )
    tools.hive_post({"kind": "finding", "body": "fyi"}, session_id=child)
    json.loads(tools.hive_inbox({}, session_id=parent))
    assert init._on_pre_llm_call(session_id=parent) is None

    init._on_post_compaction(session_id=parent, kind="summarize", reason="manual")
    line = init._on_pre_llm_call(session_id=parent)["context"]
    assert "you are primary" in line and "0 unread" in line
    assert init._on_pre_llm_call(session_id=parent) is None


def test_compaction_of_a_child_names_its_role(tmp_path, monkeypatch):
    tools, init = _wire(tmp_path, monkeypatch)
    parent, child = "sess-par", "sess-db-1"
    init._on_subagent_start(
        parent_session_id=parent, parent_turn_id="t", child_session_id=child,
        child_subagent_id="sa", child_role="db-1", child_goal="migrate",
    )
    init._on_post_compaction(session_id=child, kind="micro_summarize", reason="pre_api")
    line = init._on_pre_llm_call(session_id=child)["context"]
    assert "you are db-1" in line and "room " in line


def test_rearm_is_ttl_bounded():
    init = _load("__init__")
    init._REARM.clear()
    init._rearm_put("s1", "[swarm] x")
    assert init._rearm_take("s1") == "[swarm] x"
    assert init._rearm_take("s1") is None  # one shot
    init._rearm_put("s2", "[swarm] y")
    init._REARM["s2"] = (init.time.monotonic() - init.REARM_TTL_SECONDS - 1, "[swarm] y")
    assert init._rearm_take("s2") is None


# ── board server ─────────────────────────────────────────────────────────────


def test_board_state_payload_shape(tmp_path, monkeypatch):
    tools, init = _wire(tmp_path, monkeypatch)
    parent, child = "sess-board-parent", "sess-board-child"
    init._on_subagent_start(
        parent_session_id=parent, parent_turn_id="t", child_session_id=child,
        child_subagent_id="sa", child_role="java-1", child_goal="fix",
    )
    tools.hive_post({"kind": "finding", "subject": "S", "body": "b"}, session_id=child)
    tools.hive_claim({"action": "claim", "item": "A.java"}, session_id=child)
    tools.hive_board({"action": "set", "key": "route", "value": "north"}, session_id=child)
    tools.hive_register({"role": "tester", "goal": "verify"}, session_id=parent)

    board = _load("board_server")
    conn = _load("bus").connect(str(tmp_path / "t.db"))
    try:
        payload = board.state_payload(conn, parent, viewer=parent)
    finally:
        conn.close()
    assert payload["ok"] is True and payload["v"] == 2
    assert payload["swarm"]["id"] == parent and payload["swarm"]["short"] == parent[-8:]
    assert payload["viewer"]["is_primary"] is True
    assert payload["counts"]["members"] == 1 and payload["counts"]["pending"] == 1
    assert [m["role"] for m in payload["members"]] == ["java-1"]
    assert payload["members"][0]["status"] == "active"
    assert payload["members"][0]["unread"] >= 0
    assert [m["seq"] for m in payload["messages"]] == [1]
    assert payload["messages"][0]["sender_role"] == "java-1"
    assert payload["claims"][0]["item"] == "A.java"
    assert payload["notes"][0]["key"] == "route"
    assert payload["pending"][0]["role"] == "tester"
    assert payload["head_seq"] == 1 and payload["unread"][parent] == 1
    # read-only: rendering the board did not mark the coordinator's mail read
    conn = _load("bus").connect(str(tmp_path / "t.db"))
    try:
        assert _load("bus").unread_count(conn, parent, parent) == 1
    finally:
        conn.close()


def test_board_http_state_canvas_and_host_guard(tmp_path, monkeypatch):
    tools, init = _wire(tmp_path, monkeypatch)
    init._on_subagent_start(
        parent_session_id="sess-http", parent_turn_id="t", child_session_id="sess-hc",
        child_subagent_id="sa", child_role="r", child_goal="g",
    )
    board = _load("board_server")
    started = board.start()
    try:
        assert started["ok"] is True and started["port"] > 0
        assert started["host"] == "127.0.0.1"
        assert started["token"]  # every route needs it: loopback is not a boundary
        published = json.loads(board.state_path().read_text(encoding="utf-8"))
        assert published["port"] == started["port"]
        # 4.9.0: the file carries the URLs; the token is read out of state_url.
        assert "token" not in published
        assert _load("board_server")._token_from_urls(published) == started["token"]
        assert published["canvas_url"] == (
            f"http://127.0.0.1:{started['port']}/canvas?k={started['token']}"
        )

        def get(path, headers=None):
            sep = "&" if "?" in path else "?"
            req = urllib.request.Request(  # noqa: S310 — loopback only
                f"http://127.0.0.1:{started['port']}{path}{sep}k={started['token']}",
                headers=headers or {},
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.headers.get("Content-Type", ""), resp.read().decode()

        status, ctype, body = get("/state")
        assert status == 200 and "application/json" in ctype
        payload = json.loads(body)
        assert payload["ok"] is True and payload["swarm"]["id"] == "sess-http"

        status, ctype, html = get("/canvas")
        assert status == 200 and "text/html" in ctype
        assert 'data-board="swarm"' in html and 'id="feed"' in html
        assert "TODO(board)" not in html

        status, _, health = get("/health")
        assert status == 200 and json.loads(health)["ok"] is True

        # a non-loopback Host header is refused (DNS-rebinding guard)
        with pytest.raises(urllib.error.HTTPError) as denied:
            get("/state", headers={"Host": "evil.example"})
        assert denied.value.code == 403

        with pytest.raises(urllib.error.HTTPError) as missing:
            get("/nope")
        assert missing.value.code == 404

        # idempotent start returns the same port
        assert board.start()["port"] == started["port"]
    finally:
        board.stop()
    assert not board.state_path().exists()


def test_board_http_without_a_room_reports_empty(tmp_path, monkeypatch):
    tools, init = _wire(tmp_path, monkeypatch)
    board = _load("board_server")
    started = board.start()
    try:
        with urllib.request.urlopen(  # noqa: S310
            f"http://127.0.0.1:{started['port']}/state?k={started['token']}", timeout=5
        ) as resp:
            payload = json.loads(resp.read().decode())
        assert payload["ok"] is False and "no swarm room" in payload["error"]
    finally:
        board.stop()


# ── topology: primary → coordinator → specialists ───────────────────────────


def _tree(tmp_path, monkeypatch):
    """A live two-level room: primary → coordinator → one worker.

    Returns (tools, init, parent, coord, spec) with every member registered the
    way the host does it — through the tool for the plan, through the spawn
    hooks for the sessions.
    """
    tools, init = _wire(tmp_path, monkeypatch)
    parent, coord, spec = "sess-primary-root", "sess-coord-0001", "sess-spec-0001"
    assert init._ensure_room(parent) is True
    assert json.loads(
        tools.hive_register({"role": "coordinator", "goal": "run the wave"}, session_id=parent)
    )["ok"] is True
    init._on_subagent_start(
        parent_session_id=parent, parent_turn_id="t", child_session_id=coord,
        child_subagent_id="sa-c", child_role="coordinator", child_goal="run the wave",
    )
    assert json.loads(
        tools.hive_register(
            {"role": "worker", "name": "backend", "goal": "build the thing"},
            session_id=coord,
        )
    )["ok"] is True
    init._on_subagent_start(
        parent_session_id=coord, parent_turn_id=f"{coord}:t", child_session_id=spec,
        child_subagent_id="sa-s", child_role="backend", child_goal="build the thing",
    )
    return tools, init, parent, coord, spec


def test_role_enum_covers_primary_coordinator_specialist(bus):
    assert bus.ROLE_PRIMARY == "primary"
    assert bus.DEPTH_LIMIT == 2
    assert bus.role_kind("Coordinator") == "coordinator"
    assert bus.role_kind("engineer") == "specialist"  # alias
    assert bus.role_kind("specialist") == "specialist"
    # a lane label is not a role of its own: it is a specialist's name
    assert bus.role_kind("java-1") == ""
    assert bus.kind_of_member("java-1") == "specialist"
    assert bus.kind_of_member("", "coordinator") == "coordinator"


def test_primary_first_registration_is_the_coordinator(tmp_path, monkeypatch):
    tools, init = _wire(tmp_path, monkeypatch)
    parent = "sess-wave-root"
    assert init._ensure_room(parent) is True
    out = json.loads(
        tools.hive_register(
            {"role": "coordinator", "goal": "run the wave", "brief": "three lanes"}, session_id=parent
        )
    )
    assert out["ok"] is True and out["you_are"] == "coordinator"
    block = out["delegate_context"]
    # the coordinator brief: its own status, its workers, its spawns, its report
    for needle in (
        "COORDINATOR",
        parent,                    # room id
        "hive_status()",
        'hive_register(role="worker"',
        "delegate_task",
        'to="primary"',
        "task_done",
        "three lanes",
    ):
        assert needle in block, needle
    assert "You own the wave" in block
    # a second coordinator is refused — one per room
    dup = json.loads(
        tools.hive_register({"role": "coordinator", "goal": "again"}, session_id=parent)
    )
    assert dup["ok"] is False and "already registered" in dup["error"]
    # the primary cannot register itself
    self_reg = json.loads(
        tools.hive_register({"role": "primary", "goal": "me"}, session_id=parent)
    )
    assert self_reg["ok"] is False and "parent session" in self_reg["error"]


def test_coordinator_registers_workers_and_a_worker_cannot_register(tmp_path, monkeypatch):
    tools, init, parent, coord, spec = _tree(tmp_path, monkeypatch)
    # `spec` is coord's child, so it is a worker: the rank comes from the lineage
    members = json.loads(tools.hive_members({}, session_id=parent))
    by_session = {m["session"]: m for m in members["members"]}
    assert by_session[coord]["role_kind"] == "coordinator"
    assert by_session[spec]["role_kind"] == "leaf"
    assert by_session[spec]["parent"] == coord
    assert by_session[spec]["depth"] == 2

    # the coordinator spawns the lanes: that child is a worker
    out = json.loads(
        tools.hive_register(
            {"role": "worker", "name": "frontend", "goal": "ship the screen"}, session_id=coord
        )
    )
    assert out["ok"] is True
    assert out["you_are"] == "leaf" and out["role_kind"] == "leaf"
    block = out["delegate_context"]
    assert "WORKER" in block and "depth 2" in block
    assert 'to="coordinator"' in block
    assert "COORDINATOR" not in block

    # the worker is the bottom: registration is refused, in one line
    refused = json.loads(
        tools.hive_register({"role": "worker", "goal": "nested work"}, session_id=spec)
    )
    assert refused["ok"] is False
    assert "delegation depth is 2" in refused["error"]
    assert "\n" not in refused["error"]
    # and its refusal did not write a slot
    members = json.loads(tools.hive_members({}, session_id=parent))
    assert members["counts"]["pending"] == 1  # only the frontend lane


def test_coordinator_alias_needs_a_registered_coordinator(tmp_path, monkeypatch):
    tools, init = _wire(tmp_path, monkeypatch)
    parent, spec = "sess-flat-root", "sess-flat-spec"
    init._on_subagent_start(
        parent_session_id=parent, parent_turn_id="t", child_session_id=spec,
        child_subagent_id="sa", child_role="java-1", child_goal="work",
    )
    missing = json.loads(
        tools.hive_post(
            {"kind": "need_decision", "body": "decide", "to": "coordinator"}, session_id=spec
        )
    )
    assert missing["ok"] is False and "no coordinator registered" in missing["error"]
    # the primary alias still resolves without a coordinator
    to_primary = json.loads(
        tools.hive_post({"kind": "need_decision", "body": "decide", "to": "primary"},
                         session_id=spec)
    )
    assert to_primary["ok"] is True and to_primary["to"] == parent

    # once a coordinator exists, the name resolves to THAT session, not the primary
    coord = "sess-flat-coord"
    init._on_subagent_start(
        parent_session_id=parent, parent_turn_id="t", child_session_id=coord,
        child_subagent_id="sa-c", child_role="coordinator", child_goal="run",
    )
    to_coord = json.loads(
        tools.hive_post({"kind": "need_decision", "body": "decide", "to": "coordinator"},
                         session_id=spec)
    )
    assert to_coord["ok"] is True
    assert to_coord["to"] == coord and to_coord["to_label"] == "coordinator"


def test_primary_wakes_on_coordinator_task_done_not_worker_chatter(tmp_path, monkeypatch):
    tools, init, parent, coord, spec = _tree(tmp_path, monkeypatch)

    # worker progress/findings go up to the coordinator and never wake the primary
    tools.hive_post({"kind": "progress", "subject": "halfway", "body": "2 of 4"}, session_id=spec)
    tools.hive_post({"kind": "finding", "subject": "fyi", "body": "a path"}, session_id=spec)
    assert init._on_pre_llm_call(session_id=parent) is None
    json.loads(tools.hive_inbox({}, session_id=coord))  # the coordinator saw them

    # a worker decision request wakes its COORDINATOR, not the primary
    tools.hive_post(
        {"kind": "need_decision", "subject": "postgres or sqlite?", "body": "pick",
         "to": "coordinator"},
        session_id=spec,
    )
    assert init._on_pre_llm_call(session_id=parent) is None
    line = init._on_pre_llm_call(session_id=coord)["context"]
    assert line.startswith(f"{init.DATA_PREFIX} 1 unread · 1 needs decision · ")
    assert "postgres or sqlite?" in line and len(line) <= init.WAKE_MAX_CHARS
    json.loads(tools.hive_inbox({}, session_id=coord))

    # a worker may not shortcut the coordinator, even for a 'task_done'
    blocked = json.loads(
        tools.hive_post(
            {"kind": "task_done", "subject": "done", "body": "x", "to": "primary"},
            session_id=spec,
        )
    )
    assert blocked["ok"] is False and "coordinator" in blocked["error"]
    assert init._on_pre_llm_call(session_id=parent) is None

    # the wave closing is what wakes the primary
    tools.hive_post(
        {"kind": "task_done", "subject": "wave closed", "body": "backend + frontend landed",
         "to": "primary"},
        session_id=coord,
    )
    done = init._on_pre_llm_call(session_id=parent)["context"]
    assert "task_done" in done and "wave closed" in done
    assert "\n" not in done and len(done) <= init.WAKE_MAX_CHARS

    # a coordinator decision also wakes it
    tools.hive_post(
        {"kind": "need_decision", "subject": "ship now?", "body": "yes/no", "to": "primary"},
        session_id=coord,
    )
    both = init._on_pre_llm_call(session_id=parent)["context"]
    assert "2 unread" in both and "1 needs decision" in both


def test_hive_status_reports_the_tree_with_unread_and_status(tmp_path, monkeypatch):
    tools, init, parent, coord, spec = _tree(tmp_path, monkeypatch)
    tools.hive_post({"kind": "progress", "subject": "p", "body": "b"}, session_id=spec)
    status = json.loads(tools.hive_status({}, session_id=parent))
    assert status["ok"] is True
    tree = status["tree"]
    assert tree["depth"] == 2
    assert tree["primary"]["session"] == parent and tree["primary"]["role"] == "primary"
    assert tree["coordinator"]["session"] == coord
    assert tree["coordinator"]["role"] == "coordinator"
    assert tree["coordinator"]["status"] == "active"
    # v3: the primary's child is the coordinator; the workers hang beneath it
    assert [s["session"] for s in tree["peers"]] == [coord]
    assert tree["leaves"][0]["session"] == spec
    assert tree["leaves"][0]["role"] == "leaf"
    assert tree["leaves"][0]["label"] == "backend"
    assert tree["leaves"][0]["state"] == "active"
    assert tree["leaves"][0]["parent"] == coord
    assert status["budget"]["children_max"] == 6 and status["budget"]["leaves"] == 1
    # per-member unread rides the tree, and the reader is identified by its place
    assert isinstance(tree["coordinator"]["unread"], int)
    assert status["viewer"]["role"] == "primary" and status["viewer"]["is_primary"] is True
    assert status["viewer"]["is_coordinator"] is False
    coord_view = json.loads(tools.hive_status({}, session_id=coord))
    assert coord_view["viewer"]["role"] == "coordinator"
    assert coord_view["viewer"]["is_coordinator"] is True
