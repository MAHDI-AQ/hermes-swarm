"""Wave 28.7A Board 2.0 backend messaging tests.

Covers:
  * schema v10 additive migration from a v9 store (message_reactions + messaging columns), idempotently;
  * multi-@mention action grammar vs zero-wake ``cc:`` FYI mentions (code fences/emails ignored);
  * ``discovery_alert`` mid-turn ``child.steer`` into active siblings;
  * ``ping`` 1-turn micro-question semantics and ``handoff`` files/artifact_ids;
  * contract approvals via zero-token reactions;
  * 2-agent side huddles with ``huddle_max_turns`` default 4 and ``0 = unlimited``;
  * scoped channel routing/subscriptions and workstream auto-subscription;
  * Posted / Delivered / Acted delivery states;
  * ``/swarm wrap`` backend helper and concise vs technical board log.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from types import SimpleNamespace

import pytest
from _kit import load

bus = load("bus")
tools = load("tools")
init = load("__init__")
loop_driver = load("loop_driver")
wake_steer = load("_runner.wake_steer")
store_schema = load("store_schema")
commands = load("commands")


class _FakeCtx:
    """Minimal host context: records inject_message calls instead of driving a real agent."""

    def __init__(self) -> None:
        self.tools: list[dict] = []
        self.hooks: dict[str, object] = {}
        self.commands: dict[str, dict] = {}
        self.skills: dict[str, object] = {}
        self.prompt_sections: dict[str, object] = {}
        self.injected: list[tuple[str, str]] = []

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
        pass

    def on_unload(self, fn):
        pass

    def inject_message(self, content, *, session_key=""):
        self.injected.append((session_key, content))
        return True

    def dispatch_tool(self, name, args=None, *, session_id=""):
        return json.dumps({"ok": True})


@pytest.fixture
def board_env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    loop_driver.reset_runtime_for_start()
    ctx = _FakeCtx()
    init.register(ctx)
    tools.set_ctx(ctx)
    init._PLUGIN_CTX = ctx
    conn = bus.connect(db, pooled=False)
    root = f"sw_b2_{uuid.uuid4().hex[:8]}"
    yield SimpleNamespace(home=tmp_path, db=db, conn=conn, ctx=ctx, root=root)
    loop_driver.shutdown_runtime()
    loop_driver.reset_runtime_for_start()
    tools.set_ctx(None)
    init._PLUGIN_CTX = None
    try:
        bus.close_pooled(db)
    except Exception:
        pass


def _seed_team(env, **extra_members) -> str:
    conn, root = env.conn, env.root
    bus.scope_open(conn, root_swarm_id=root, owner_session="owner1", tier="B", vision_anchor="Board 2.0", scope_id=root)
    bus.roster_upsert(conn, root, "owner1", role_name="coordinator", role_profile="coordinator", parent_session="owner1")
    bus.roster_upsert(conn, root, "w1", role_name="backend", role_profile="coder", parent_session="owner1")
    bus.roster_upsert(conn, root, "w2", role_name="qa", role_profile="verifier", parent_session="owner1")
    bus.roster_upsert(conn, root, "w3", role_name="docs", role_profile="coder", parent_session="owner1")
    for sid, kwargs in extra_members.items():
        bus.roster_upsert(conn, root, sid, role_name=kwargs.get("role_name", sid),
                          role_profile=kwargs.get("role_profile", "coder"), parent_session="owner1",
                          **{k: v for k, v in kwargs.items() if k not in ("role_name", "role_profile")})
    st = bus.step_create(conn, root, name="board-work", role_profile="coder")
    bus.step_claim_cas(conn, root, "w1", role_name="backend", step_id=st)
    return st


def _injected_sessions(env) -> list[str]:
    return [key for key, _ in env.ctx.injected]


# ── schema v10 additive migration ────────────────────────────────────────────


def test_v10_migration_from_v9_is_additive_and_idempotent(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    db = bus.db_path()
    conn = bus.connect(db)
    try:
        bus.scope_open(conn, root_swarm_id="sw_v9_up", owner_session="owner_v9", tier="B", vision_anchor="Upgrade", scope_id="sw_v9_up")
        bus.roster_upsert(conn, "sw_v9_up", "w_v9", role_name="coder", role_profile="coder", parent_session="owner_v9")
        bus.post_msg(conn, "sw_v9_up", "owner_v9", "owner", "info", "pre-v10 row")
    finally:
        bus.close_pooled(db)

    # Rewind to a real v9 shape: no reaction table, no Board 2.0 columns/events.
    raw = sqlite3.connect(db)
    for idx in ("idx_messages_channel", "idx_messages_thread_kind"):
        raw.execute(f"DROP INDEX IF EXISTS {idx}")
    raw.execute("DROP TABLE IF EXISTS message_reactions")
    for col in ("thread_kind", "mentions_json", "cc_mentions_json", "read_by_json", "acted_by_json"):
        raw.execute(f"ALTER TABLE messages DROP COLUMN {col}")
    raw.execute("PRAGMA user_version = 9")
    raw.commit()
    assert raw.execute("SELECT COUNT(*) FROM messages WHERE scope_id='sw_v9_up'").fetchone()[0] == 1
    assert "mentions_json" not in {r[1] for r in raw.execute("PRAGMA table_info(messages)").fetchall()}
    raw.close()

    upgraded = bus.connect(db)
    try:
        assert int(upgraded.execute("PRAGMA user_version").fetchone()[0]) == store_schema.SCHEMA_VERSION >= 10
        tables = {str(r[0]) for r in upgraded.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert "message_reactions" in tables
        assert set(store_schema.V10_TABLES) <= tables
        assert set(store_schema.V10_TABLES) <= set(store_schema.ALL_TABLES)
        assert len(store_schema.ALL_TABLES) == 24
        cols = {str(r[1]) for r in upgraded.execute("PRAGMA table_info(messages)").fetchall()}
        assert {"channel", "thread_kind", "mentions_json", "cc_mentions_json", "read_by_json", "acted_by_json"} <= cols
        row = upgraded.execute("SELECT body, mentions_json, cc_mentions_json, read_by_json, acted_by_json FROM messages WHERE scope_id='sw_v9_up'").fetchone()
        assert row["body"] == "pre-v10 row"
        assert json.loads(row["mentions_json"]) == []
        assert json.loads(row["cc_mentions_json"]) == []
        assert json.loads(row["read_by_json"]) == {}
        assert json.loads(row["acted_by_json"]) == {}
        assert upgraded.execute("PRAGMA quick_check").fetchone()[0] == "ok"

        # Idempotent re-run keeps the row and version.
        store_schema.ensure_schema(upgraded)
        store_schema.ensure_v10_board_schema(upgraded)
        assert int(upgraded.execute("PRAGMA user_version").fetchone()[0]) == store_schema.SCHEMA_VERSION
        assert upgraded.execute("SELECT COUNT(*) FROM messages WHERE scope_id='sw_v9_up'").fetchone()[0] == 1
        assert upgraded.execute("SELECT COUNT(*) FROM message_reactions").fetchone()[0] == 0
    finally:
        bus.close_pooled(db)


# ── mention grammar / wake accuracy ──────────────────────────────────────────


def test_multi_mention_action_wake_and_cc_zero_wake(board_env):
    env = board_env
    root, conn = env.root, env.conn
    _seed_team(env)
    res = json.loads(tools.hive_post(
        {"message": "@backend and @qa please verify the board; cc: @docs", "channel": "contracts"},
        session_id="owner1",
    ))
    assert res["ok"] is True, res
    assert set(res["mentions"]) == {"w1", "w2"}
    assert res["cc"] == ["w3"]
    assert any(h.endswith("backend") or "backend" in h for h in res["woke"])
    assert any("qa" in h for h in res["woke"])
    assert set(res["mentions"]) == {"w1", "w2"}
    assert not any("docs" in h for h in res["woke"]), "cc mentions must never trigger an LLM wake"
    assert "w3" not in _injected_sessions(env), "cc mentions must never trigger an LLM wake"

    msg_row = conn.execute("SELECT * FROM messages WHERE scope_id=? AND id=?", (root, res["message_id"])).fetchone()
    assert json.loads(msg_row["mentions_json"]) == ["w1", "w2"]
    assert json.loads(msg_row["cc_mentions_json"]) == ["w3"]
    assert msg_row["channel"] == "contracts"

    # cc is inbox-linked: docs sees it when reading its inbox later, with zero wake.
    ib = bus.inbox_bounded(conn, root, "w3", channel="contracts", advance=False)
    assert any(int(m["id"]) == int(res["message_id"]) for m in ib["messages"])
    cc_msg = next(m for m in ib["messages"] if int(m["id"]) == int(res["message_id"]))
    assert cc_msg["cc_mentions"] == ["w3"]
    assert cc_msg["mentions"] == ["w1", "w2"]


def test_mention_parser_ignores_code_fences_emails_and_separates_cc(board_env):
    env = board_env
    root, conn = env.root, env.conn
    _seed_team(env)
    parsed = bus.resolve_message_mentions(
        conn, root,
        "Ping @backend and foo@example.com, ignore `@qa` and ```@docs```; cc: @docs @qa",
        sender_session="owner1",
        names=bus.clamped_roster_names(conn, root, "owner1"),
    )
    assert parsed["action_sessions"] == ["w1"]
    assert set(parsed["cc_sessions"]) == {"w2", "w3"}
    assert "example" not in " ".join(parsed["action_sessions"])
    assert "docs" in parsed["cc_tokens"]

    # Explicit mentions[]/cc=[] arguments are additive with inline tokens.
    res = json.loads(tools.hive_post(
        {"message": "explicit routing", "mentions": ["@backend"], "cc": ["@docs"]},
        session_id="owner1",
    ))
    assert res["ok"] is True, res
    assert res["mentions"] == ["w1"]
    assert res["cc"] == ["w3"]
    assert "w3" not in _injected_sessions(env)


# ── discovery_alert mid-turn child.steer ─────────────────────────────────────


class _SteerChild:
    def __init__(self) -> None:
        self.steers: list[tuple[str, int]] = []

    def steer(self, text: str, *, ticket: int | None = None) -> bool:
        self.steers.append((text, int(ticket or 0)))
        return True

    def withdraw_steer(self, ticket: int) -> bool:
        return True


def test_discovery_alert_steers_active_siblings_mid_turn(board_env):
    env = board_env
    root, conn = env.root, env.conn
    _seed_team(env)
    child = _SteerChild()
    key = (root, "w2")
    loop_driver._ACTIVE_RUNNERS[key] = {"agent": child, "exiting": False, "subagent_id": "sa-w2"}
    try:
        res = json.loads(tools.hive_post(
            {"kind": "discovery_alert", "message": "Shared premise broke: schema is now v10"},
            session_id="w1",
        ))
        assert res["ok"] is True, res
        assert res["kind"] == "discovery_alert"
        assert "w2" in res["mentions"]
        assert child.steers, "active sibling must receive a mid-turn child.steer"
        steer_text, steer_ticket = child.steers[0]
        assert "Hold On" in steer_text and "Shared premise broke" in steer_text
        assert steer_ticket == int(res["message_id"])
        # The alert is stored as a first-class kind and renders as a priority directive.
        row = conn.execute("SELECT kind, channel FROM messages WHERE scope_id=? AND id=?", (root, res["message_id"])).fetchone()
        assert row["kind"] == "discovery_alert"
        unread = bus.unread_mentions_for(conn, root, "w2")
        assert any(m["kind"] == "discovery_alert" for m in unread)
        rendered = wake_steer.render_wake_inbox([dict(r) for r in unread], owners=frozenset({"owner1"}))
        assert any("Hold On" in line and "[discovery_alert]" in line for line in rendered["directive_lines"])
    finally:
        loop_driver._ACTIVE_RUNNERS.pop(key, None)


# ── ping / handoff / contract ────────────────────────────────────────────────


def test_ping_is_one_turn_and_requires_a_single_addressee(board_env):
    env = board_env
    root, conn = env.root, env.conn
    _seed_team(env)
    bad = json.loads(tools.hive_post({"kind": "ping", "message": "anybody there?"}, session_id="owner1"))
    assert bad["ok"] is False
    res = json.loads(tools.hive_post(
        {"kind": "ping", "to": "@qa", "message": "Does /state include mentions?"},
        session_id="owner1",
    ))
    assert res["ok"] is True, res
    assert res["kind"] == "ping"
    assert res["mentions"] == ["w2"]
    row = conn.execute("SELECT kind, to_session FROM messages WHERE scope_id=? AND id=?", (root, res["message_id"])).fetchone()
    assert row["kind"] == "ping" and row["to_session"] == "w2"
    assert wake_steer._is_priority_directive({"kind": "ping", "to_session": "w2"})
    rendered = wake_steer.render_wake_inbox([{"id": int(res["message_id"]), "kind": "ping", "sender_name": "coordinator",
                                               "body": "Does /state include mentions?"}], owners=frozenset({"owner1"}))
    assert any("[ping]" in line and "1-turn answer" in line for line in rendered["directive_lines"])
    assert any("qa" in h for h in res["woke"])
    assert res["mentions"] == ["w2"]


def test_handoff_carries_files_and_artifact_ids(board_env):
    env = board_env
    root, conn = env.root, env.conn
    _seed_team(env)
    art = bus.artifact_add(conn, root, "w1", "parser-report", type_value="report", body="parser proof")
    scratch = bus.scratch_root_for_owner("", root, base_db_path=str(env.db))
    scratch.mkdir(parents=True, exist_ok=True)
    handoff_file = scratch / "handoff.txt"
    handoff_file.write_text("baton", encoding="utf-8")
    res = json.loads(tools.hive_post(
        {
            "kind": "handoff",
            "to": "@qa",
            "channel": "contracts",
            "message": "Baton pass: parser is ready",
            "files": [str(handoff_file)],
            "artifact_ids": [int(art["id"])],
        },
        session_id="w1",
    ))
    assert res["ok"] is True, res
    assert res["kind"] == "handoff"
    assert len(res.get("attachments") or []) >= 2
    ib = bus.inbox_bounded(conn, root, "w2", channel="contracts", advance=False)
    msg = next(m for m in ib["messages"] if int(m["id"]) == int(res["message_id"]))
    assert msg["handoff"]["to"] == "w2"
    assert any(str(handoff_file) in f for f in msg["handoff"]["files"])
    assert int(art["id"]) in msg["handoff"]["artifact_ids"]
    assert "handoff" in wake_steer._DIRECTIVE_KINDS


def test_contract_approval_reactions_and_board_seq_address(board_env):
    env = board_env
    root, conn = env.root, env.conn
    _seed_team(env)
    # Push several messages so board_seq and internal id diverge (e.g. sibling-scope traffic).
    for i in range(3):
        bus.post_msg(conn, root, "owner1", "coordinator", "info", f"filler {i}", channel="general")
    conn.execute("UPDATE scope_counters SET next_board_seq = next_board_seq + 10 WHERE root_swarm_id=?", (root,))
    conn.commit()
    res = json.loads(tools.hive_post(
        {"kind": "contract", "channel": "contracts", "message": "API shape contract", "mentions": ["@qa", "@docs"]},
        session_id="owner1",
    ))
    assert res["ok"] is True, res
    assert res["contract"]["satisfied"] is False
    seq = int(res["board_seq"])
    assert seq != int(res["message_id"])
    approved = bus.react_to_message(conn, root, seq, "approved", "w2")
    assert approved["ok"] is True
    assert approved["contract"]["satisfied"] is True
    assert approved["contract"]["approved"] == ["w2"]
    # Via tool handler reaction shortcut, addressed by board_seq too.
    res2 = json.loads(tools.hive_post({"reaction": "veto", "react_to": seq}, session_id="w3"))
    assert res2["ok"] is True and res2["reaction"] == "veto"
    assert res2["contract"]["satisfied"] is False
    # Sender's own approval never counts.
    bus.react_to_message(conn, root, seq, "approved", "owner1")
    assert bus.contract_status(conn, root, seq)["satisfied"] is False


# ── side huddles ─────────────────────────────────────────────────────────────


def test_huddle_default_cap_and_zero_unlimited(board_env):
    env = board_env
    root, conn = env.root, env.conn
    _seed_team(env)
    r1 = json.loads(tools.hive_post({"message": "huddle turn 1", "thread_kind": "huddle", "thread_id": "hud-1"}, session_id="w1"))
    assert r1["ok"] is True, r1
    assert r1["thread_kind"] == "huddle"
    assert r1["huddle"]["max_turns"] == 4 and r1["huddle"]["turns"] == 1
    assert json.loads(tools.hive_post({"message": "turn 2", "thread_kind": "huddle", "thread_id": "hud-1"}, session_id="w2"))["ok"] is True
    # A third agent cannot join a 2-agent side huddle.
    third = json.loads(tools.hive_post({"message": "turn 3", "thread_kind": "huddle", "thread_id": "hud-1"}, session_id="w3"))
    assert third["ok"] is False and "huddle" in third["error"].lower()
    assert json.loads(tools.hive_post({"message": "turn 3", "thread_kind": "huddle", "thread_id": "hud-1"}, session_id="w1"))["ok"] is True
    assert json.loads(tools.hive_post({"message": "turn 4", "thread_kind": "huddle", "thread_id": "hud-1"}, session_id="w2"))["ok"] is True
    capped = json.loads(tools.hive_post({"message": "turn 5", "thread_kind": "huddle", "thread_id": "hud-1"}, session_id="w1"))
    assert capped["ok"] is False and "cap" in capped["error"].lower()
    st = bus.huddle_status(conn, root, "hud-1")
    assert st["turns"] == 4 and st["max_turns"] == 4 and st["full"] is True

    # 0 = unlimited must be preserved, never coerced back to 4.
    u1 = json.loads(tools.hive_post(
        {"message": "unlimited 1", "thread_kind": "huddle", "thread_id": "hud-unlim", "huddle_max_turns": 0},
        session_id="w1",
    ))
    assert u1["ok"] is True, u1
    assert u1["huddle"]["max_turns"] == 0 and u1["huddle"]["unlimited"] is True
    for i in range(2, 7):
        sid_send = "w1" if i % 2 else "w2"
        rr = json.loads(tools.hive_post(
            {"message": f"unlimited {i}", "thread_kind": "huddle", "thread_id": "hud-unlim"}, session_id=sid_send,
        ))
        assert rr["ok"] is True, (i, rr)
    st_u = bus.huddle_status(conn, root, "hud-unlim")
    assert st_u["turns"] == 6 and st_u["max_turns"] == 0 and st_u["full"] is False and st_u["remaining"] is None


# ── channels & subscriptions ─────────────────────────────────────────────────


def test_channel_subscriptions_and_workstream_autosubscribe(board_env):
    env = board_env
    root, conn = env.root, env.conn
    _seed_team(env, w_ws={"role_name": "billing-dev", "role_profile": "coder", "allowed_paths": ["billing/api.py"]})
    assert bus.normalise_board_channel("#ws:Billing") == "ws:billing"
    subs = bus.channel_subscriptions(conn, root, "w_ws")
    assert "ws:billing" in subs and subs != ["*"]
    assert bus.is_subscribed_to_channel(conn, root, "w_ws", "ws:billing") is True
    assert bus.is_subscribed_to_channel(conn, root, "w_ws", "announcements") is False

    # Posting to a #ws channel auto-subscribes the sender and mentioned teammates.
    res = json.loads(tools.hive_post(
        {"message": "@billing-dev check the invoice schema", "channel": "#ws:billing"},
        session_id="owner1",
    ))
    assert res["ok"] is True, res
    assert res["channel"] == "ws:billing"
    assert bus.is_subscribed_to_channel(conn, root, "w1" if "w1" in res["mentions"] else "w_ws", "ws:billing")
    assert bus.is_subscribed_to_channel(conn, root, "owner1", "ws:billing")

    # Explicit subscribe_channel is idempotent and preserves direct channels.
    bus.subscribe_channel(conn, root, "w1", "contracts")
    bus.subscribe_channel(conn, root, "w1", "contracts")
    subs_w1 = bus.channel_subscriptions(conn, root, "w1")
    assert subs_w1.count("contracts") == 1 and "contracts" in subs_w1

    # Subscribed-only inbox aggregates channels; default inbox stays channel-scoped.
    bus.post_msg(conn, root, "owner1", "coordinator", "info", "announcement text", channel="announcements")
    bus.post_msg(conn, root, "owner1", "coordinator", "info", "contracts text", channel="contracts")
    sub_ib = json.loads(tools.hive_inbox({"channel": "subscribed", "since_seq": 0}, session_id="w1"))
    assert sub_ib["ok"] is True
    channels = {m["channel"] for m in sub_ib["messages"]}
    assert "contracts" in channels and "announcements" not in channels
    cat = bus.board_channel_catalog(conn, root)
    assert any(c["channel"] == "contracts" and c["count"] >= 1 for c in cat)


# ── reactions & delivery states ──────────────────────────────────────────────


def test_reactions_and_posted_delivered_acted_states(board_env):
    env = board_env
    root, conn = env.root, env.conn
    _seed_team(env)
    for _ in range(2):
        bus.post_msg(conn, root, "owner1", "coordinator", "info", "filler", channel="main")
    conn.execute("UPDATE scope_counters SET next_board_seq = next_board_seq + 10 WHERE root_swarm_id=?", (root,))
    conn.commit()
    ref = bus.post_msg(conn, root, "w1", "backend", "info", "Please review this", to_session="w2", channel="main")
    seq = int(ref.board_seq)
    assert seq != int(ref)
    st0 = bus.message_delivery_state(conn, root, seq)
    assert st0["state"] == "posted" and st0["badge"] == "Posted"

    ack = bus.react_to_message(conn, root, seq, "ack", "w2")
    assert ack["reactions"]["ack"] == 1
    st1 = bus.message_delivery_state(conn, root, seq)
    assert st1["state"] == "delivered" and st1["badge"] == "Delivered"
    assert bus.message_reactions(conn, root, seq)[0]["actor_name"] == "qa"
    # Replacing the same actor's reaction never duplicates rows.
    bus.react_to_message(conn, root, seq, "eyes", "w2")
    assert bus.reaction_counts(conn, root, seq)["ack"] == 0
    assert bus.reaction_counts(conn, root, seq)["eyes"] == 1
    with pytest.raises(ValueError):
        bus.react_to_message(conn, root, seq, "clap", "w2")

    # Decision-grade reaction -> Acted.
    bus.react_to_message(conn, root, seq, "approved", "w2")
    st2 = bus.message_delivery_state(conn, root, seq)
    assert st2["state"] == "acted" and st2["badge"] == "Acted"

    # Reading the message in a receipt marks Delivered; explicit acted mark -> Acted.
    ref2 = bus.post_msg(conn, root, "w1", "backend", "info", "read receipt check", to_session="w2", channel="main")
    bus.post_msg(conn, root, "w1", "backend", "info", "pointer bump", channel="main")
    assert bus.message_delivery_state(conn, root, ref2)["state"] == "posted"
    ib = bus.inbox_bounded(conn, root, "w2", channel="main", advance=True)
    assert any(int(m["id"]) == int(ref2) for m in ib["messages"])
    assert bus.message_delivery_state(conn, root, ref2)["state"] == "delivered"
    assert bus.mark_message_acted(conn, root, int(ref2), "w2") is True
    final_st = bus.message_delivery_state(conn, root, ref2)
    assert final_st["state"] == "acted" and final_st["badge"] == "Acted"

    # Inbox messages carry Board 2.0 enrichment fields.
    enriched = next(m for m in ib["messages"] if int(m["id"]) == int(ref2))
    assert "delivery_state" in enriched and "reactions" in enriched and "mentions" in enriched


# ── wrap helper + log toggle ─────────────────────────────────────────────────


def test_wrap_helper_and_concise_vs_technical_log(board_env):
    env = board_env
    root, conn = env.root, env.conn
    _seed_team(env)
    bus.post_msg(conn, root, "w1", "backend", "info", "parser implemented", channel="main")
    bus.post_msg(conn, root, "owner1", "coordinator", "discovery_alert", "premise changed", channel="announcements")
    dry = json.loads(tools.swarm_wrap_helper(conn, root, session_id="owner1", post_summary=False))
    assert dry["ok"] is True
    assert "Wrap-up" in dry["summary"] and dry["message_count"] >= 2
    assert dry["step_counts"].get("active", 0) >= 1
    assert any(s.get("status") == "active" for s in dry["open_steps"])
    posted = json.loads(tools.swarm_wrap_helper(conn, root, session_id="owner1", post_summary=True))
    assert posted["ok"] is True and posted["posted"] is True
    row = conn.execute("SELECT kind, pinned, body FROM messages WHERE scope_id=? AND id=?", (root, posted["message_id"])).fetchone()
    assert row["kind"] == "status" and int(row["pinned"]) == 1 and "Wrap-up" in row["body"]
    concise = bus.scope_log(conn, root, style="concise")
    technical = bus.scope_log(conn, root, style="technical")
    assert concise and technical and concise != technical
    assert any("#" in line for line in concise)
    assert any("delivery=" in line for line in technical)


def test_swarm_wrap_command_dispatches_the_helper(board_env):
    env = board_env
    root, conn = env.root, env.conn
    _seed_team(env)
    bus.post_msg(conn, root, "w1", "backend", "info", "parser implemented", channel="main")
    out = commands._qol_dispatch(env.ctx, "owner1", "wrap")
    assert out and "hermes-swarm wrap" in out and "Wrap-up" in out, out
    assert "pinned status card" in out
    row = conn.execute("SELECT kind, pinned FROM messages WHERE scope_id=? ORDER BY id DESC LIMIT 1", (root,)).fetchone()
    assert row["kind"] == "status" and int(row["pinned"]) == 1
