"""6.0 — the tree has a ceiling, and each rank holds only what it can use.

Hermes caps children *per parent*. With depth 3 that allows 1 + 6 + 36 agents,
which on a rate-limited account starves every lane at once. The plugin therefore
owns the only number that counts the whole tree, and enforces it at the one
place a spawn can be refused: the tool call that would make it.

The second half is the tool surface: a worker holds the coordination set and
nothing else, because every schema it can see is context it pays for on every
turn.
"""

from __future__ import annotations

from _kit import load as _load


def _wire(tmp_path, monkeypatch, cap: int = 8):
    tools, mod, bus = _load("tools"), _load("__init__"), _load("bus")
    monkeypatch.setattr(tools, "_db_path", lambda: str(tmp_path / "t.db"))
    monkeypatch.setattr(bus, "SWARM_MAX_MEMBERS", cap)
    return tools, mod, bus, bus.connect(str(tmp_path / "t.db"))


def _room(conn, bus, members: int, name: str = "chat-a") -> str:
    bus.ensure_swarm(conn, name)
    for i in range(members):
        bus.register_child(conn, name, f"lane-{i}", f"sa-{i}", f"role-{i}", "goal", "leaf", name)
    conn.commit()
    return name


# ── the ceiling ─────────────────────────────────────────────────────────────


def test_a_spawn_past_the_tree_ceiling_is_blocked(tmp_path, monkeypatch):
    _, mod, bus, conn = _wire(tmp_path, monkeypatch, cap=2)
    try:
        _room(conn, bus, 2)
    finally:
        conn.close()

    out = mod._on_pre_tool_call(tool_name="delegate_task", args={"goal": "x"}, session_id="lane-0")
    assert out is not None and out["action"] == "block"
    assert "ceiling is 2" in out["message"]
    # The message must name the way forward, not just the refusal.
    assert "hive_retire" in out["message"] or "hive_close" in out["message"]


def test_the_primary_hits_the_same_ceiling_because_the_tree_is_full(tmp_path, monkeypatch):
    """The primary is the room's parent, not a member — but the room is still full."""
    _, mod, bus, conn = _wire(tmp_path, monkeypatch, cap=2)
    try:
        _room(conn, bus, 2)
        assert bus.live_member_count(conn, "chat-a") == 2  # the primary is not counted
    finally:
        conn.close()
    out = mod._on_pre_tool_call(tool_name="delegate_task", args={}, session_id="chat-a")
    assert out is not None and out["action"] == "block"


def test_below_the_ceiling_a_spawn_is_allowed(tmp_path, monkeypatch):
    _, mod, bus, conn = _wire(tmp_path, monkeypatch, cap=8)
    try:
        _room(conn, bus, 2)
    finally:
        conn.close()
    assert mod._on_pre_tool_call(tool_name="delegate_task", args={}, session_id="lane-0") is None
    assert mod._on_pre_tool_call(tool_name="delegate_task", args={}, session_id="chat-a") is None


def test_retiring_a_lane_frees_a_slot(tmp_path, monkeypatch):
    _, mod, bus, conn = _wire(tmp_path, monkeypatch, cap=2)
    try:
        _room(conn, bus, 2)
        assert mod._on_pre_tool_call(tool_name="delegate_task", args={}, session_id="lane-0")["action"] == "block"
        bus.retire_member(conn, "chat-a", "lane-0", "done")
        assert bus.live_member_count(conn, "chat-a") == 1
    finally:
        conn.close()
    assert mod._on_pre_tool_call(tool_name="delegate_task", args={}, session_id="lane-1") is None


def test_a_room_may_carry_its_own_ceiling(tmp_path, monkeypatch):
    """One room can ask for more than the process default without editing config."""
    _, mod, bus, conn = _wire(tmp_path, monkeypatch, cap=2)
    try:
        _room(conn, bus, 2)
        conn.execute("UPDATE swarms SET max_members=4 WHERE swarm_id='chat-a'")
        conn.commit()
        assert bus.member_cap(conn, "chat-a") == 4
    finally:
        conn.close()
    assert mod._on_pre_tool_call(tool_name="delegate_task", args={}, session_id="lane-0") is None


def test_a_closed_room_does_not_block_anything(tmp_path, monkeypatch):
    _, mod, bus, conn = _wire(tmp_path, monkeypatch, cap=1)
    try:
        _room(conn, bus, 1)
        bus.close_room(conn, "chat-a", "chat-a")
    finally:
        conn.close()
    assert mod._on_pre_tool_call(tool_name="delegate_task", args={}, session_id="chat-a") is None


def test_the_cap_is_clamped_to_something_survivable(tmp_path):
    bus = _load("bus")
    assert bus.set_member_cap(1000) == bus.MEMBER_CAP_CEILING
    assert bus.set_member_cap(0) == bus.MEMBER_CAP_FLOOR
    assert bus.set_member_cap("nonsense") >= bus.MEMBER_CAP_FLOOR


# ── the tool surface ────────────────────────────────────────────────────────


class _Ctx:
    """Just enough of the plugin context to see what register() publishes."""

    def __init__(self):
        self.tools: dict[str, str] = {}

    def register_tool(self, **kwargs):
        self.tools[kwargs["name"]] = kwargs["toolset"]

    def get_config(self, key, default=None):
        return default

    def __getattr__(self, name):
        def _noop(*args, **kwargs):
            return None

        return _noop


CORE = {
    "hive_post", "hive_inbox", "hive_read", "hive_trace", "hive_diff",
    "hive_board", "hive_claim", "hive_release", "hive_status", "hive_members",
    "hive_brief", "hive_result", "hive_step", "hive_escalate",
}
MANAGE = {
    "hive_rename", "hive_plan", "hive_kill", "hive_close",
    "hive_register", "hive_retire", "hive_wake",
}


def test_every_tool_belongs_to_the_rank_that_can_use_it():
    mod = _load("__init__")
    ctx = _Ctx()
    mod.register(ctx)
    assert set(ctx.tools) == CORE | MANAGE
    assert {n for n, ts in ctx.tools.items() if ts == mod.TOOLSET} == CORE
    assert {n for n, ts in ctx.tools.items() if ts == mod.TOOLSET_MANAGE} == MANAGE


def test_the_two_sets_do_not_overlap_and_cover_the_manifest():
    mod = _load("__init__")
    ctx = _Ctx()
    mod.register(ctx)
    assert mod.TOOLSET != mod.TOOLSET_MANAGE
    # A worker paying for a management schema it may never call is the cost this split removes.
    assert len(CORE) == 14 and len(MANAGE) == 7
