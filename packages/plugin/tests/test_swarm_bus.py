"""swarm-bus contract tests: bus storage behavior + handler/registration wiring.

Run inside the Hermes venv, FROM THIS DIRECTORY (pytest must not be handed a
path above the plugin root — the plugin's own ``__init__.py`` would then be
collected as a test package and fail on its relative imports):
  cd <plugin>/tests
  <hermes-home>/hermes-agent/venv/Scripts/python.exe -m pytest test_swarm_bus.py -q
"""

from __future__ import annotations

import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest

PLUGIN_DIR = Path(__file__).resolve().parent.parent

_PKG_NAME = "swarm_bus_test_pkg"


def _pkg():
    """Stand-in parent package so relative imports resolve like the host loader.

    The real loader imports the plugin as ``hermes_plugins.<slug>`` with the
    plugin dir on ``__path__``; this mirrors that contract under a test-only
    name. Modules are loaded once and shared, so ``__init__`` and the test
    see the same ``tools``/``bus`` objects.
    """
    pkg = sys.modules.get(_PKG_NAME)
    if pkg is None or getattr(pkg, "__swarm_test_placeholder__", False):
        pkg = types.ModuleType(_PKG_NAME)
        pkg.__path__ = [str(PLUGIN_DIR)]
        pkg.__package__ = _PKG_NAME
        pkg.__swarm_test_placeholder__ = True
        sys.modules[_PKG_NAME] = pkg
    return pkg


_loaded: dict[str, object] = {}


def _load(name: str):
    _pkg()
    modname = _PKG_NAME if name == "__init__" else f"{_PKG_NAME}.{name}"
    if name in _loaded:
        return _loaded[name]
    # Adopt a module the package import already pulled in (e.g. ``__init__``'s
    # relative imports) so identity holds across loads.
    existing = sys.modules.get(modname)
    if existing is not None and not getattr(existing, "__swarm_test_placeholder__", False):
        _loaded[name] = existing
        return existing
    if name == "__init__":
        file = PLUGIN_DIR / "__init__.py"
        spec = importlib.util.spec_from_file_location(
            modname, file, submodule_search_locations=[str(PLUGIN_DIR)]
        )
    else:
        file = PLUGIN_DIR / f"{name}.py"
        spec = importlib.util.spec_from_file_location(modname, file)
    module = importlib.util.module_from_spec(spec)
    sys.modules[modname] = module
    spec.loader.exec_module(module)
    _loaded[name] = module
    return module


@pytest.fixture()
def bus():
    return _load("bus")


@pytest.fixture()
def conn(bus):
    c = bus.connect(":memory:")
    yield c
    c.close()


def _swarm(conn, bus, parent="psess", turn="pturn") -> str:
    return bus.ensure_swarm(conn, parent, turn)


# ── storage: rooms, membership, cursors ─────────────────────────────────────


def test_one_room_per_session(bus, conn):
    """A session owns exactly one room; later turns reuse it."""
    first = _swarm(conn, bus, parent="p", turn="t1")
    second = _swarm(conn, bus, parent="p", turn="t2")
    assert first == second == "p"
    assert bus.latest_swarm_for_parent(conn, "p") == "p"
    assert bus.latest_swarm_for_parent(conn, "nobody") is None
    other = _swarm(conn, bus, parent="q", turn="t9")
    assert other == "q" and other != first


def test_post_and_inbox_roundtrip(conn, bus):
    swarm = _swarm(conn, bus)
    bus.register_child(conn, swarm, "child-a", "sub-a", "researcher", "gather")
    bus.register_child(conn, swarm, "child-b", "sub-b", "writer", "write")
    mid = bus.post(
        conn, swarm, "researcher ab12", "researcher", "finding", "Ore map",
        "vein at x=3", None, sender_session="child-a",
    )
    assert mid == 1
    box = bus.inbox(conn, swarm, "child-b")
    assert box["count"] == 1
    msg = box["messages"][0]
    assert msg["kind"] == "finding" and msg["subject"] == "Ore map"
    # sender does not receive its own message; second read is empty
    assert bus.inbox(conn, swarm, "child-a")["count"] == 0
    assert bus.inbox(conn, swarm, "child-b")["count"] == 0


def test_new_member_gets_no_pre_join_backlog(conn, bus):
    """A member joining a long-running room starts clean: only mail sent after
    it joins counts as unread."""
    swarm = _swarm(conn, bus)
    bus.post(conn, swarm, "parent", "parent", "finding", "Old", "old traffic", None,
             sender_session="parent-session")
    bus.post(conn, swarm, "parent", "parent", "need_decision", "Old2", "old too", None,
             sender_session="parent-session")
    bus.register_child(conn, swarm, "child-late", "s-late", "writer", "write")
    assert bus.unread_count(conn, swarm, "child-late") == 0
    assert bus.inbox(conn, swarm, "child-late")["count"] == 0
    bus.post(conn, swarm, "parent", "parent", "directive", "New", "fresh mail", None,
             sender_session="parent-session")
    assert bus.unread_count(conn, swarm, "child-late") == 1
    box = bus.inbox(conn, swarm, "child-late")
    assert box["count"] == 1 and box["messages"][0]["subject"] == "New"


def test_unread_count_kinds_filter(conn, bus):
    swarm = _swarm(conn, bus)
    bus.register_child(conn, swarm, "child-a", "", "", "")
    bus.post(conn, swarm, "x", "", "finding", "F", "f", None, sender_session="s-x")
    bus.post(conn, swarm, "x", "", "need_decision", "D", "d", None, sender_session="s-x")
    assert bus.unread_count(conn, swarm, "child-a") == 2
    assert bus.unread_count(conn, swarm, "child-a", kinds=("need_decision",)) == 1
    assert bus.unread_count(conn, swarm, "child-a", kinds=("question",)) == 0


def test_broadcast_skips_sender_only(conn, bus):
    swarm = _swarm(conn, bus)
    bus.register_child(conn, swarm, "child-a", "", "", "")
    assert bus.inbox(conn, swarm, "child-a")["count"] == 0
    bus.post(
        conn, swarm, "parent", "parent", "directive", "Go", "start now", None,
        sender_session="parent-session",
    )
    assert bus.inbox(conn, swarm, "child-a")["count"] == 1


def test_direct_message_visibility(conn, bus):
    swarm = _swarm(conn, bus)
    bus.register_child(conn, swarm, "child-a", "", "", "")
    bus.register_child(conn, swarm, "child-b", "", "", "")
    bus.register_child(conn, swarm, "child-c", "", "", "")
    bus.post(conn, swarm, "parent", "parent", "directive", "You", "do this", "child-b")
    assert bus.inbox(conn, swarm, "child-b")["count"] == 1
    assert bus.inbox(conn, swarm, "child-c")["count"] == 0
    # unknown addressee rejected
    with pytest.raises(ValueError):
        bus.post(conn, swarm, "parent", "parent", "directive", "X", "y", "child-zzz")


def test_kind_and_bounds_enforced(conn, bus):
    swarm = _swarm(conn, bus)
    with pytest.raises(ValueError):
        bus.post(conn, swarm, "p", "", "nonsense", "s", "b", None)
    with pytest.raises(ValueError):
        bus.post(conn, swarm, "p", "", "finding", "s", "", None)
    with pytest.raises(ValueError):
        bus.post(conn, swarm, "p", "", "finding", "s", "x" * 2001, None)
    with pytest.raises(ValueError):
        bus.note_set(conn, swarm, "", "v", "p")
    with pytest.raises(ValueError):
        bus.note_set(conn, swarm, "k", "x" * 4001, "p")


# ── claims ───────────────────────────────────────────────────────────────────


def test_claim_excludes_rival_renews_and_expires(conn, bus):
    swarm = _swarm(conn, bus)
    assert bus.claim(conn, swarm, "area-1", "holder-a", 600)["ok"] is True
    rival = bus.claim(conn, swarm, "area-1", "holder-b", 600)
    assert rival["ok"] is False and rival["held_by"] == "holder-a"
    # the holder may re-claim (renewal) and it stays theirs
    renew = bus.claim(conn, swarm, "area-1", "holder-a", 600)
    assert renew["ok"] is True
    held = bus.open_claims(conn, swarm)
    assert len(held) == 1 and held[0]["holder"] == "holder-a"
    assert bus.release(conn, swarm, "area-1", "holder-b")["ok"] is False
    assert bus.release(conn, swarm, "area-1", "holder-a")["ok"] is True
    assert bus.claim(conn, swarm, "area-1", "holder-b", 600)["ok"] is True
    # expiry: backdate and reclaim
    conn.execute("UPDATE claims SET expires_ts=? WHERE swarm_id=?", (0.0, swarm))
    conn.commit()
    assert bus.open_claims(conn, swarm) == []
    assert bus.claim(conn, swarm, "area-1", "holder-a", 600)["ok"] is True


def test_claim_takeover_after_expiry_is_allowed_atomically(conn, bus):
    """The conflict branch fires only for an unexpired rival claim; an expired
    claim can be taken without a prior sweep."""
    swarm = _swarm(conn, bus)
    assert bus.claim(conn, swarm, "zone", "holder-a", 600)["ok"] is True
    conn.execute("UPDATE claims SET expires_ts=? WHERE swarm_id=?", (0.0, swarm))
    conn.commit()
    taken = bus.claim(conn, swarm, "zone", "holder-b", 600)
    assert taken["ok"] is True
    held = {c["item"]: c["holder"] for c in bus.open_claims(conn, swarm)}
    assert held == {"zone": "holder-b"}


# ── board, departure ─────────────────────────────────────────────────────────


def test_board_set_get_list(conn, bus):
    swarm = _swarm(conn, bus)
    bus.note_set(conn, swarm, "decision", "go north", "parent")
    note = bus.note_get(conn, swarm, "decision")
    assert note and note["value"] == "go north" and note["updated_by"] == "parent"
    assert bus.note_get(conn, swarm, "missing") is None
    listed = bus.note_list(conn, swarm)
    assert [n["key"] for n in listed] == ["decision"]


def test_departure_marks_roster_and_note(conn, bus):
    swarm = _swarm(conn, bus)
    bus.register_child(conn, swarm, "child-a", "s-a", "scout", "explore")
    bus.post(conn, swarm, "scout", "scout", "finding", "S", "saw ore", None)
    bus.depart_child(conn, swarm, "child-a", "completed", "mapped the north vein")
    members = bus.roster(conn, swarm)
    assert members[0]["status"] == "completed"
    notes = {n["key"]: n for n in bus.note_list(conn, swarm)}
    assert any(k.startswith("departed:") for k in notes)
    # departed child no longer owns the swarm
    assert bus.swarm_of_child(conn, "child-a") is None


def test_departure_of_unknown_child_writes_no_ghost_note(conn, bus):
    swarm = _swarm(conn, bus)
    bus.depart_child(conn, swarm, "never-registered", "completed", "summary text")
    assert bus.roster(conn, swarm) == []
    assert bus.note_list(conn, swarm) == []


def test_status_orders_active_first(conn, bus):
    swarm = _swarm(conn, bus)
    bus.register_child(conn, swarm, "child-old", "", "scout", "")
    bus.depart_child(conn, swarm, "child-old", "completed", "")
    bus.register_child(conn, swarm, "child-new", "", "writer", "")
    st = bus.status(conn, swarm)
    assert st["members_active"] == 1 and st["members_total"] == 2
    assert [m["child_session"] for m in st["roster"]] == ["child-new", "child-old"]


def test_resolve_swarm_ref(conn, bus):
    _swarm(conn, bus, parent="20260930_104619_40fc49")
    _swarm(conn, bus, parent="20260930_130118_bf00ea")
    assert bus.resolve_swarm_ref(conn, "20260930_130118_bf00ea") == "20260930_130118_bf00ea"
    assert bus.resolve_swarm_ref(conn, "bf00ea") == "20260930_130118_bf00ea"
    assert bus.resolve_swarm_ref(conn, "40fc49") == "20260930_104619_40fc49"
    assert bus.resolve_swarm_ref(conn, "000000") is None
    assert bus.resolve_swarm_ref(conn, "") is None


def test_resolve_swarm_ref_legacy_multi_room_and_ambiguity(conn, bus):
    """Several legacy turn-keyed rooms of ONE session are not ambiguity; two
    different sessions sharing a suffix are."""
    for swarm_id, parent, created in (
        ("sessA:t1", "sessA", 1.0),
        ("sessA:t2", "sessA", 2.0),
        ("sessB", "sessB", 3.0),
    ):
        conn.execute(
            "INSERT INTO swarms(swarm_id, parent_session, parent_turn, created_ts) VALUES(?,?,?,?)",
            (swarm_id, parent, "", created),
        )
    conn.commit()
    assert bus.resolve_swarm_ref(conn, "sessA") == "sessA:t2"
    conn.execute(
        "INSERT INTO swarms(swarm_id, parent_session, parent_turn, created_ts) VALUES(?,?,?,?)",
        ("other-sessA", "other-sessA", "", 4.0),
    )
    conn.commit()
    assert bus.resolve_swarm_ref(conn, "sessA") is None
    assert bus.resolve_swarm_ref(conn, "sessB") == "sessB"


# ── registration surface ─────────────────────────────────────────────────────


def test_registration_declares_manifest_surface():
    init = _load("__init__")
    schemas = _load("schemas")

    recorded = {"tools": [], "hooks": [], "commands": [], "skills": []}

    class Ctx:
        def register_tool(self, name, **kw):
            recorded["tools"].append((name, kw.get("toolset"), kw.get("schema"), kw.get("handler")))

        def register_hook(self, name, fn):
            recorded["hooks"].append((name, fn))

        def register_command(self, name, fn, **kw):
            recorded["commands"].append(name)

        def register_skill(self, name, path):
            recorded["skills"].append((name, path))

    init.register(Ctx())
    tool_names = [t[0] for t in recorded["tools"]]
    assert tool_names == [
        "hive_post",
        "hive_inbox",
        "hive_read",
        "hive_rename",
        "hive_trace",
        "hive_plan",
        "hive_diff",
        "hive_kill",
        "hive_close",
        "hive_board",
        "hive_claim",
        "hive_release",
        "hive_status",
        "hive_register",
        "hive_members",
        "hive_retire",
        "hive_wake",
        "hive_escalate",
        "hive_brief",
        "hive_result",
        "hive_step",
        ]
    # 6.0 split the surface by rank: a worker holds the coordination set and not
    # the management one, because every schema it sees is context it pays for.
    # Both sets are still this plugin's, and every tool belongs to exactly one.
    assert all(t[1] in ("swarm-bus", "swarm-manage") for t in recorded["tools"])
    assert {t[1] for t in recorded["tools"]} == {"swarm-bus", "swarm-manage"}
    assert all(callable(t[3]) for t in recorded["tools"])
    assert {h[0] for h in recorded["hooks"]} == {
        "pre_tool_call",
        "subagent_start",
        "subagent_stop",
        "transform_tool_result",
        "pre_llm_call",
        "post_compaction",
    }
    assert recorded["commands"] == ["swarm"]
    assert recorded["skills"] and recorded["skills"][0][0] == "swarm-cooperation"

    # schemas match the registered handlers one-to-one
    by_name = {
        "hive_post": schemas.SWARM_POST,
        "hive_inbox": schemas.SWARM_INBOX,
        "hive_read": schemas.SWARM_READ,
        "hive_close": schemas.SWARM_CLOSE,
        "hive_rename": schemas.SWARM_RENAME,
        "hive_trace": schemas.SWARM_TRACE,
        "hive_plan": schemas.SWARM_PLAN,
        "hive_diff": schemas.SWARM_DIFF,
        "hive_board": schemas.SWARM_BOARD,
        "hive_claim": schemas.SWARM_CLAIM,
        "hive_release": schemas.SWARM_RELEASE,
        "hive_status": schemas.SWARM_STATUS,
        "hive_register": schemas.SWARM_REGISTER,
        "hive_members": schemas.SWARM_MEMBERS,
        "hive_retire": schemas.SWARM_RETIRE,
        "hive_wake": schemas.SWARM_WAKE,
        "hive_kill": schemas.SWARM_KILL,
        "hive_brief": schemas.SWARM_BRIEF,
        "hive_result": schemas.SWARM_RESULT,
        "hive_step": schemas.SWARM_STEP,
        "hive_escalate": schemas.SWARM_ESCALATE,
    }
    for name, _, schema, _ in recorded["tools"]:
        assert schema is by_name[name]
        assert schema["name"] == name


# ── hook + handler wiring ────────────────────────────────────────────────────


def test_handlers_resolve_roles_without_swarm():
    tools = _load("tools")
    out = json.loads(tools.hive_status({}, session_id="ghost-session"))
    assert out["ok"] is False and "no active swarm" in out["error"]


def _wire(tmp_path, monkeypatch):
    tools = _load("tools")
    monkeypatch.setattr(tools, "_db_path", lambda: str(tmp_path / "t.db"))
    return tools, _load("__init__")


def test_helper_joins_the_parent_room(tmp_path, monkeypatch):
    """Nested spawns must land in the same room as the lead that spawned them."""
    tools, init = _wire(tmp_path, monkeypatch)
    parent, lead = "sess-root", "sess-lead-1"
    init._on_subagent_start(
        parent_session_id=parent, parent_turn_id="turn-1", child_session_id=lead,
        child_subagent_id="sa-0", child_role="orchestrator", child_goal="lead work",
    )
    init._on_subagent_start(
        parent_session_id=lead, parent_turn_id=f"{lead}:t", child_session_id="sess-helper-1",
        child_subagent_id="sa-0-0", child_role="leaf", child_goal="helper work",
    )
    init._on_subagent_start(
        parent_session_id=lead, parent_turn_id=f"{lead}:t", child_session_id="sess-helper-2",
        child_subagent_id="sa-0-1", child_role="leaf", child_goal="helper work 2",
    )
    bus = _load("bus")
    c = bus.connect(str(tmp_path / "t.db"))
    try:
        assert bus.swarm_of_child(c, lead) == parent
        assert bus.swarm_of_child(c, "sess-helper-1") == parent
        assert bus.swarm_of_child(c, "sess-helper-2") == parent
        st = bus.status(c, parent)
        assert st["members_total"] == 3 and st["members_active"] == 3
    finally:
        c.close()
    # the lead can post and its helper can read it — same room end to end
    posted = json.loads(
        tools.hive_post({"kind": "directive", "body": "build the parser"}, session_id=lead)
    )
    assert posted["ok"] is True and posted["swarm_id"] == parent
    box = json.loads(tools.hive_inbox({}, session_id="sess-helper-1"))
    assert box["ok"] is True and box["count"] == 1


def test_handler_flow_parent_and_children(tmp_path, monkeypatch):
    tools, init = _wire(tmp_path, monkeypatch)
    parent, turn = "psess-1", "pturn-1"
    child_a, child_b = "child-session-aaaa", "child-session-bbbb"
    # simulate the lifecycle hooks the host would fire
    init._on_subagent_start(
        parent_session_id=parent, parent_turn_id=turn, child_session_id=child_a,
        child_subagent_id="sub-a", child_role="scout", child_goal="explore",
    )
    init._on_subagent_start(
        parent_session_id=parent, parent_turn_id=turn, child_session_id=child_b,
        child_subagent_id="sub-b", child_role="writer", child_goal="record",
    )
    posted = json.loads(
        tools.hive_post(
            {"kind": "finding", "subject": "Ore", "body": "vein found"}, session_id=child_a
        )
    )
    assert posted["ok"] is True
    box = json.loads(tools.hive_inbox({}, session_id=child_b))
    assert box["ok"] is True and box["count"] == 1
    assert json.loads(tools.hive_inbox({}, session_id=child_b))["count"] == 0
    claimed = json.loads(tools.hive_claim({"action": "claim", "item": "north"}, session_id=child_a))
    assert claimed["ok"] is True
    rival = json.loads(tools.hive_claim({"action": "claim", "item": "north"}, session_id=child_b))
    assert rival["ok"] is False
    noted = json.loads(
        tools.hive_board({"action": "set", "key": "route", "value": "north"}, session_id=child_a)
    )
    assert noted["ok"] is True
    status = json.loads(tools.hive_status({}, session_id=parent))
    assert status["ok"] is True and status["members_active"] == 2
    assert sorted(m["child"] for m in status["roster"]) == ["ion-aaaa", "ion-bbbb"]
    # mail notice appended to a plain tool result for the child with unread mail
    bus = _load("bus")
    conn = bus.connect(str(tmp_path / "t.db"))
    try:
        swarm = bus.swarm_of_child(conn, child_b)
        assert swarm is not None
        n = bus.unread_count(conn, swarm, child_b)
        assert n == 0  # child_b already read
        bus.post(conn, swarm, "parent", "parent", "directive", "Move", "go south", None)
    finally:
        conn.close()
    noticed = init._on_transform_tool_result(
        tool_name="terminal", args={}, result="done", session_id=child_b, status="ok"
    )
    assert noticed is not None and "[swarm-bus] 1 unread message" in noticed
    # own tools never get the notice
    assert (
        init._on_transform_tool_result(
            tool_name="hive_post", args={}, result="ok", session_id=child_b, status="ok"
        )
        is None
    )
    # departure captured with summary note
    init._on_subagent_stop(
        parent_session_id=parent, child_session_id=child_a,
        child_role="scout", child_summary="mapped north", child_status="completed",
    )
    status2 = json.loads(tools.hive_status({}, session_id=parent))
    assert status2["members_active"] == 1
    assert any(str(n.get("key", "")).startswith("departed:") for n in status2["notes"])


def test_parent_poke_is_need_decision_only_and_active_gated(tmp_path, monkeypatch):
    tools, init = _wire(tmp_path, monkeypatch)
    parent = "psess-poke"
    child = "child-poke-aaaa"
    init._on_subagent_start(
        parent_session_id=parent, parent_turn_id="t1", child_session_id=child,
        child_subagent_id="s", child_role="leaf", child_goal="work",
    )
    bus = _load("bus")
    conn = bus.connect(str(tmp_path / "t.db"))
    try:
        # a broadcast finding alone never pokes the parent
        bus.post(conn, parent, child, "leaf", "finding", "F", "fyi", None,
                 sender_session=child)
    finally:
        conn.close()
    assert (
        init._on_transform_tool_result(
            tool_name="terminal", args={}, result="ok", session_id=parent, status="ok"
        )
        is None
    )
    conn = bus.connect(str(tmp_path / "t.db"))
    try:
        bus.post(conn, parent, child, "leaf", "need_decision", "D", "decide!", None,
                 sender_session=child)
    finally:
        conn.close()
    noticed = init._on_transform_tool_result(
        tool_name="terminal", args={}, result="ok", session_id=parent, status="ok"
    )
    assert noticed is not None and "1 unread decision request" in noticed
    # the wake-up is ONE compact line: totals, decisions, oldest decision
    poked = init._on_pre_llm_call(session_id=parent)
    assert poked is not None
    line = poked["context"]
    assert line.startswith(_load("__init__").DATA_PREFIX) and "\n" not in line and len(line) <= 300
    assert "1 needs decision" in line and "need_decision" in line
    # once the parent reads, both notices go quiet
    box = json.loads(tools.hive_inbox({}, session_id=parent))
    assert box["ok"] is True and box["count"] >= 1
    assert (
        init._on_transform_tool_result(
            tool_name="terminal", args={}, result="ok", session_id=parent, status="ok"
        )
        is None
    )
    # after the last child finishes, the finished room never nags again
    init._on_subagent_stop(
        parent_session_id=parent, child_session_id=child,
        child_role="leaf", child_summary="done", child_status="completed",
    )
    conn = bus.connect(str(tmp_path / "t.db"))
    try:
        bus.post(conn, parent, child, "leaf", "need_decision", "D2", "again", None,
                 sender_session=child)
    finally:
        conn.close()
    assert (
        init._on_transform_tool_result(
            tool_name="terminal", args={}, result="ok", session_id=parent, status="ok"
        )
        is None
    )


def test_swarm_command_launch_status_and_ref(tmp_path, monkeypatch):
    init = _load("__init__")
    # the launch now opens this session's room: keep it out of the real profile
    monkeypatch.setattr(_load("tools"), "_db_path", lambda: str(tmp_path / "t.db"))
    calls: list[dict] = []
    injected: list[dict] = []

    class Ctx:
        def dispatch_tool(self, name, args, **kwargs):
            calls.append({"name": name, "args": args, **kwargs})
            return json.dumps(
                {
                    "ok": True,
                    "swarm_id": kwargs.get("session_id") or args.get("ref"),
                    "members_active": 1,
                    "members_total": 1,
                    "roster": [
                        {"child": "ild-aaaa", "role": "leaf", "status": "active",
                         "child_session": "child-aaaa"}
                    ],
                    "recent": [], "claims": [], "notes": [],
                }
            )

        def inject_message(self, content, role="user", *, session_key=None):
            injected.append({"content": content, "role": role, "session_key": session_key})
            return True

    handler = init._make_swarm_handler(Ctx())
    monkeypatch.setattr(init, "_session_env_session", lambda: "sess-live-1")

    # bare /swarm STARTS a swarm: a real turn is queued into this session
    out = handler("")
    assert "launch queued" in out, out
    assert injected and injected[0]["session_key"] == "sess-live-1"
    assert "Start a cooperating swarm" in injected[0]["content"]
    assert "this session's current work" in injected[0]["content"]
    assert not calls  # a launch is not a lookup

    # an instruction starts a swarm for that goal
    out_g = handler("plan implementation via /hermes-swarm-coordination")
    assert "launch queued" in out_g
    assert "this goal: plan implementation via /hermes-swarm-coordination" in injected[1]["content"]

    # status shows THIS session's room (view, not launch)
    out_s = handler("status")
    assert calls[-1]["session_id"] == "sess-live-1" and calls[-1]["args"] == {}
    assert "Swarm sess-live-1" in out_s and "ild-aaaa" in out_s

    # a ref shows another session's room
    out_r = handler("bf00ea")
    assert calls[-1]["args"] == {"ref": "bf00ea"} and calls[-1]["session_id"] == ""
    assert "Swarm bf00ea" in out_r

    # help documents the launcher
    assert "START a swarm" in handler("help")

    # launch refusal (consent off) is explained, not silent
    class CtxRefuse(Ctx):
        def inject_message(self, content, role="user", *, session_key=None):
            return False

    out_ref = init._make_swarm_handler(CtxRefuse())("")
    assert "allow_gateway_injection" in out_ref

    # a host without the injector degrades to a clear instruction
    class CtxNoInject:
        def dispatch_tool(self, name, args, **kwargs):  # pragma: no cover
            raise AssertionError("should not dispatch")

    out_old = init._make_swarm_handler(CtxNoInject())("")
    assert "normal chat message" in out_old

    # status with no resolvable session is self-describing
    monkeypatch.setattr(init, "_session_env_session", lambda: "")

    class CtxFail(Ctx):
        def dispatch_tool(self, name, args, **kwargs):
            return json.dumps({"ok": False, "error": "no active swarm for this session"})

    out3 = init._make_swarm_handler(CtxFail())("status")
    assert "no active swarm" in out3
    assert "session=(unresolved)" in out3
    assert "/swarm starts a swarm in this session" in out3


def test_session_env_key_fallback(monkeypatch):
    init = _load("__init__")
    monkeypatch.delenv("HERMES_SESSION_ID", raising=False)
    monkeypatch.setenv("HERMES_SESSION_KEY", "sess-key-9")
    assert init._session_env_session() == "sess-key-9"
