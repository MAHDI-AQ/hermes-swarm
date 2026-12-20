"""v27 Wave 3.1 — zero-loss priority wake inbox (CTX-05) & post-compaction re-arm (CTX-03).

CTX-05: a wake prompt must render 100% of unread priority directives (steer /
need_decision / contract / direct owner order) chronologically, fill the rest of the
20-message display cap with the newest `info` chatter, and append an omitted-info notice.
The wake watermark may only move over messages the teammate actually saw.

CTX-03: a compacted teammate must be told its active step, role, worktree / workspace
root, allowed paths, acceptance/evidence command and constraints again.
"""

from __future__ import annotations

import json

import pytest
from _kit import load

bus = load("bus")
tools = load("tools")
init = load("__init__")
loop_driver = load("loop_driver")
wake_steer = load("_runner.wake_steer")
pre_llm = load("_hooks.pre_llm")


class _FakeCtx:
    """Minimal host ctx (tools/hooks registration + delegate_task dispatch capture)."""

    def __init__(self, config: dict | None = None):
        self.config = config or {}
        self.tools: list[dict] = []
        self.hooks: dict[str, object] = {}
        self.commands: dict[str, dict] = {}
        self.skills: dict[str, object] = {}
        self.prompt_sections: dict[str, object] = {}
        self.delegation_providers: list[object] = []
        self.unload_callbacks: list[object] = []
        self.injected: list[tuple[str, str]] = []
        self.dispatched: list[tuple[str, dict]] = []

    def register_tool(self, *, name, toolset, schema, handler):
        self.tools.append({"name": name, "toolset": toolset, "schema": schema, "handler": handler})

    def register_hook(self, name, fn):
        self.hooks[name] = fn

    def register_command(self, name, fn, **kwargs):
        self.commands[name] = {"fn": fn, **kwargs}

    def register_skill(self, name, path):
        self.skills[name] = path

    def register_system_prompt_section(self, name, fn, **kwargs):
        self.prompt_sections[name] = fn

    def register_delegation_provider(self, provider):
        self.delegation_providers.append(provider)

    def on_unload(self, fn):
        self.unload_callbacks.append(fn)

    def inject_message(self, content, *, session_key=""):
        self.injected.append((session_key, content))
        return True

    def dispatch_tool(self, name, args=None, *, session_id=""):
        self.dispatched.append((name, dict(args or {})))
        return json.dumps({"ok": True})


@pytest.fixture()
def ax_env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    loop_driver.reset_runtime_for_start()
    ctx = _FakeCtx({"claims_enforce": "refuse", "max_members": 8})
    init.register(ctx)
    tools.set_ctx(ctx)
    init._PLUGIN_CTX = ctx
    conn = bus.connect(db, pooled=False)
    yield tmp_path, db, conn, ctx
    loop_driver.shutdown_runtime()
    loop_driver.reset_runtime_for_start()
    tools.set_ctx(None)
    init._PLUGIN_CTX = None
    try:
        conn.close()
    except Exception:
        pass
    bus.close_pooled(db)


def _capture_wake(monkeypatch) -> list[dict]:
    """Force the persistent-runner path and capture the exact wake prompt text."""
    seen: list[dict] = []

    def _fake_submit(**kw):
        seen.append(dict(kw))
        return {"ok": True, "queued": True, "mode": "persistent_runner"}

    monkeypatch.setattr(loop_driver, "_can_persistent_resume", lambda *a, **k: True)
    monkeypatch.setattr(loop_driver, "_submit_persistent_child_turn", _fake_submit)
    return seen


def _seed(conn, *, sid: str, owner: str = "owner_1", role: str = "coder"):
    bus.scope_open(
        conn,
        root_swarm_id=sid,
        owner_session=owner,
        tier="B",
        vision_anchor={"goal": "Ship the UTC timestamp fix", "constraints": "no schema churn"},
        scope_id=sid,
    )
    bus.roster_upsert(
        conn,
        sid,
        "coder_1",
        role_name=role,
        role_profile="coder",
        parent_session="coord_1",
        subagent_id="sa-coder-1",
        goal="Ship the UTC timestamp fix",
        endpoint="openrouter",
    )
    bus.roster_upsert(
        conn,
        sid,
        "coord_1",
        role_name="coordinator",
        role_profile="coordinator",
        parent_session=owner,
    )
    bus.roster_park(conn, sid, "coder_1", next_state="waiting")


def test_wave31_early_steer_survives_thirty_info_posts(ax_env, monkeypatch):
    """1 early steer + 30 info posts: the steer is rendered (never evicted) and obeyed."""
    _, db, conn, ctx = ax_env
    sid = "sw-ctx05-steer"
    _seed(conn, sid=sid)
    steer_id = bus.post_msg(
        conn, sid, "owner_1", "owner", "steer",
        "@coder-1 FREEZE: use timezone.utc everywhere, then rerun pytest -q",
        to_session="coder_1",
    )
    info_ids = [
        bus.post_msg(conn, sid, "coord_1", "coordinator", "info", f"progress note {i}", to_session="coder_1")
        for i in range(1, 31)
    ]
    seen = _capture_wake(monkeypatch)
    bus.close_pooled(db)

    res = loop_driver.wake_teammate(
        sid, sid, "coder_1", "resume your lane", ctx=ctx, conn=conn, by_session="owner_1"
    )
    assert res["ok"] is True and res["woke"] is True, res
    assert len(seen) == 1, seen
    text = seen[0]["wakeup_text"]

    # The directive is rendered, with its kind badge, and it is not truncated away.
    assert "Priority directives" in text
    assert "[steer]" in text
    assert "FREEZE: use timezone.utc everywhere" in text

    # 100% of directives rendered; the remaining cap is filled with the *newest* info posts.
    assert "progress note 30" in text
    assert "progress note 11" not in text
    assert "progress note 12" in text
    # 30 info - 19 rendered slots = 11 omitted, announced honestly.
    assert "(+11 older info posts omitted — call hive_inbox to read)" in text

    # Watermark only covers what was rendered: the newest rendered id (last info post).
    member = bus.member_row(conn, sid, "coder_1")
    assert int(member["last_wake_seq"]) == int(info_ids[-1])
    steer_row = conn.execute(
        "SELECT steer_delivered_ts FROM messages WHERE scope_id=? AND id=?", (sid, steer_id)
    ).fetchone()
    assert steer_row["steer_delivered_ts"] is not None

    # Ordering is chronological inside each band, and directives come first.
    assert text.index("[steer]") < text.index("progress note 12")
    assert text.index("progress note 12") < text.index("progress note 30")


def test_wave31_steer_buried_mid_stream_is_never_skipped(ax_env, monkeypatch):
    """A steer posted after 10 info posts still renders, and the watermark cannot skip it."""
    _, db, conn, ctx = ax_env
    sid = "sw-ctx05-mid"
    _seed(conn, sid=sid)
    before = [
        bus.post_msg(conn, sid, "coord_1", "coordinator", "info", f"early chatter {i}", to_session="coder_1")
        for i in range(1, 11)
    ]
    steer_id = bus.post_msg(
        conn, sid, "owner_1", "owner", "need_decision",
        "@coder-1 Which clock source should the reconciler use?",
        to_session="coder_1",
    )
    after = [
        bus.post_msg(conn, sid, "coord_1", "coordinator", "info", f"late chatter {i}", to_session="coder_1")
        for i in range(1, 26)
    ]
    seen = _capture_wake(monkeypatch)
    bus.close_pooled(db)

    res = loop_driver.wake_teammate(
        sid, sid, "coder_1", "resume your lane", ctx=ctx, conn=conn, by_session="owner_1"
    )
    assert res["ok"] is True, res
    text = seen[0]["wakeup_text"]
    assert "[need_decision]" in text and "Which clock source" in text
    # Old chatter is dropped from the prompt, new chatter is kept.
    assert "early chatter 1" not in text
    assert f"late chatter {len(after)}" in text
    member = bus.member_row(conn, sid, "coder_1")
    assert int(member["last_wake_seq"]) == int(after[-1])
    assert int(member["last_wake_seq"]) > int(steer_id) > int(before[-1])


def test_wave31_direct_owner_info_outranks_peer_chatter(ax_env, monkeypatch):
    """A direct `info` order from the owner is a directive, not chatter."""
    _, db, conn, ctx = ax_env
    sid = "sw-ctx05-owner"
    _seed(conn, sid=sid)
    peer = [
        bus.post_msg(conn, sid, "coord_1", "coordinator", "info", f"peer chatter {i}", to_session="coder_1")
        for i in range(1, 31)
    ]
    order_id = bus.post_msg(
        conn, sid, "owner_1", "owner", "info",
        "@coder-1 drop the retry shim, ship the plain fix",
        to_session="coder_1",
    )
    seen = _capture_wake(monkeypatch)
    bus.close_pooled(db)

    res = loop_driver.wake_teammate(
        sid, sid, "coder_1", "resume your lane", ctx=ctx, conn=conn, by_session="owner_1"
    )
    assert res["ok"] is True, res
    text = seen[0]["wakeup_text"]
    assert "Priority directives" in text
    assert "drop the retry shim" in text
    assert text.index("drop the retry shim") < text.index("peer chatter 30")
    assert int(bus.member_row(conn, sid, "coder_1")["last_wake_seq"]) == int(peer[-1]) + 1
    assert int(order_id) == int(peer[-1]) + 1


def test_wave31_watermark_tracks_rendered_messages_only(ax_env, monkeypatch):
    """With more info than the cap, the watermark lands on the newest rendered message."""
    _, db, conn, ctx = ax_env
    sid = "sw-ctx05-cap"
    _seed(conn, sid=sid)
    ids = [
        bus.post_msg(conn, sid, "coord_1", "coordinator", "info", f"noise {i}", to_session="coder_1")
        for i in range(1, 41)
    ]
    seen = _capture_wake(monkeypatch)
    bus.close_pooled(db)

    res = loop_driver.wake_teammate(
        sid, sid, "coder_1", "resume your lane", ctx=ctx, conn=conn, by_session="owner_1"
    )
    assert res["ok"] is True, res
    text = seen[0]["wakeup_text"]
    assert "noise 40" in text and "noise 21" in text and "noise 20" not in text
    assert "(+20 older info posts omitted — call hive_inbox to read)" in text
    assert int(bus.member_row(conn, sid, "coder_1")["last_wake_seq"]) == int(ids[-1])
    # Nothing was rendered twice: the next wake sees an empty inbox.
    assert bus.unread_mentions_for(conn, sid, "coder_1", include_broadcast=False) == []


def test_wave31_render_wake_inbox_renders_every_directive_past_cap():
    """Unit contract: directives are never capped away, info selection is newest-first."""
    unread = []
    for i in range(1, 26):
        steer = i % 5 == 0
        unread.append(
            {"id": i, "kind": "steer" if steer else "info", "to_session": "coder_1",
             "sender_session": "owner_1" if steer else "peer_s", "sender_name": "owner" if steer else "peer",
             "body": f"msg {i}"}
        )
    out = wake_steer.render_wake_inbox(unread, cap=20)
    assert out["directives"] == 5
    assert len(out["directive_lines"]) == 5
    assert out["info_rendered"] == 15
    assert out["info_omitted"] == 5
    # All five directives are present, in chronological order.
    joined = "\n".join(out["directive_lines"])
    positions = [joined.index(f"[steer] @owner: msg {i}") for i in (5, 10, 15, 20, 25)]
    assert positions == sorted(positions)
    # Newest info posts fill the rest of the cap.
    assert [ln for ln in out["chatter_lines"]][-1].endswith("msg 24")
    assert len(out["rendered_ids"]) == 20
    assert out["steer_ids"] == [5, 10, 15, 20, 25]


def test_wave31_compacted_worker_reloads_paths(ax_env, monkeypatch, tmp_path):
    """CTX-03: post-compaction re-arm restores step, role, worktree, paths and evidence cmd."""
    _, db, conn, ctx = ax_env
    sid = "sw-ctx03-rearm"
    worktree = str(tmp_path / "wt" / "sw-ctx03-rearm_auth")
    bus.scope_open(
        conn,
        root_swarm_id=sid,
        owner_session="owner_3",
        tier="B",
        vision_anchor={
            "goal": "Make timestamps timezone-aware",
            "constraints": "no new dependencies",
            "acceptance": "pytest -q tests/test_time.py passes",
        },
        loop_spec={"project_root": str(tmp_path / "repo"), "opt_in": True},
        scope_id=sid,
    )
    bus.roster_upsert(
        conn,
        sid,
        "coder_3",
        role_name="auth-lane",
        role_profile="coder",
        parent_session="coord_3",
        subagent_id="sa-c3",
        worktree_path=worktree,
        allowed_paths=["src/time_utils.py", "tests/test_time.py"],
        goal="Make timestamps timezone-aware",
        endpoint="openrouter",
    )
    step_id = bus.step_create(
        conn,
        sid,
        name="utc-migration",
        role_profile="coder",
        evidence_cmd="pytest -q tests/test_time.py",
        work_packet={
            "objective": "Replace naive datetime.utcnow with aware datetime.now(timezone.utc)",
            "allowed_paths": ["src/time_utils.py", "tests/test_time.py"],
            "out_of_scope": "Do not touch migrations/",
            "acceptance_cmd": "pytest -q tests/test_time.py",
        },
        lane_key="auth-lane",
        requires_verdict=1,
    )
    conn.execute(
        "UPDATE steps SET child_session=?, status='active', attempt=2 WHERE scope_id=? AND step_id=?",
        ("coder_3", sid, step_id),
    )
    conn.commit()
    bus.roster_park(conn, sid, "coder_3", next_state="waiting")
    bus.close_pooled(db)

    # The host compacts the worker's context...
    ctx.hooks["post_compaction"](
        session_id="coder_3",
        old_session_id="coder_3",
        reason="token_budget",
        messages_removed=120,
    )
    # ...and the very next turn must re-arm it.
    out = ctx.hooks["pre_llm_call"](
        session_id="coder_3",
        platform="subagent",
        user_message="continue",
    )
    assert isinstance(out, dict) and out.get("context"), out
    text = out["context"]

    assert "worker re-arm" in text
    assert f"#{step_id}" in text
    assert "@auth-lane" in text and "coder" in text
    assert worktree in text
    assert "src/time_utils.py" in text and "tests/test_time.py" in text
    assert "pytest -q tests/test_time.py" in text
    assert "Do not touch migrations/" in text
    assert "no new dependencies" in text
    assert "Replace naive datetime.utcnow" in text
