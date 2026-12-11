"""v25 COLD-08: rotated compaction must preserve the Primary's scope binding and keep gates closed.

The host delivers a rotated commit as ``post_compaction(session_id=NEW, old_session_id=OLD, ...)``
(agent/compaction_events.py). The scope row keeps the old owner/member id, so the new tip must be
resolved through the alias/lineage route in the tool layer and the gate layer - not only in hooks -
and a session that is armed but cannot be bound at all must fail closed.
"""

from __future__ import annotations

import contextlib
import json
import threading
from pathlib import Path

import pytest
from _kit import load

init = load("__init__")
bus = load("bus")
tools = load("tools")
loop_driver = load("loop_driver")


def _clear_all_runtime_state() -> None:
    for lock_attr, col_attr in (
        ("_LIVE_LOCK", "LIVE_ACTIVITY"),
        ("_REARM_LOCK", "_REARM_QUEUE"),
        ("_REARM_LOCK", "_REARM"),
        ("_TERMINAL_LOCK", "_TERMINAL_OUTPUTS"),
        ("_STREAK_LOCK", "_FAILURE_STREAK"),
        ("_STREAK_LOCK", "_CONSEC_ERR"),
        ("_TIP_ALIAS_LOCK", "_TIP_ALIAS_MAP"),
        ("_TIP_ALIAS_LOCK", "_TIP_ALIASES"),
        ("_GIT_SHA_LOCK", "_GIT_SHA_CACHE"),
        ("_SPAWN_CTX_LOCK", "_SPAWN_CONTEXT"),
        ("_NON_SWARM_LOCK", "_NON_SWARM_SEEN"),
        ("_NON_SWARM_LOCK", "_NON_SWARM_LOCKED"),
        ("_OPT_IN_LOCK", "_LIVE_LLM_SESSIONS"),
        ("_OPT_IN_LOCK", "_SWARM_OPT_IN_SESSIONS"),
        ("_OPT_IN_LOCK", "_SLASH_OPT_IN_SESSIONS"),
        ("_OPT_IN_LOCK", "_OPT_OUT_SESSIONS"),
        ("_OPT_IN_LOCK", "_TURN_STATUS_ONLY_SESSIONS"),
        ("_OPT_IN_LOCK", "_STICKY_PROMPT_MODE"),
        ("_ROLE_HINT_LOCK", "_ROLE_HINT_QUEUE"),
        ("_REPLAY_LOCK", "_REPLAY_COOLDOWN"),
        ("_SEEN_STEER_LOCK", "_SEEN_STEERS"),
        ("_SEEN_STEER_LOCK", "_FINAL_NOTICES_DELIVERED"),
        ("_RECENT_SWARM_LOCK", "_RECENT_SWARM_SESSIONS"),
        ("_TITLED_PASTE_LOCK", "_TITLED_PASTE_SESSIONS"),
        ("_COORDS_LOCK", "_SESSION_COORDS"),
        ("_SESSION_COORDS_LOCK", "_SESSION_COORDS"),
        ("_SESSION_COORDS_LOCK", "_SESSION_KEY_TO_IDS"),
        ("_SETTLE_LOCK", "_SETTLED_TIMERS"),
        ("_COLD_FAST_LOCK", "_KNOWN_COLD_SESSIONS"),
    ):
        lock = getattr(init, lock_attr, None)
        coll = getattr(init, col_attr, None)
        if lock is not None and coll is not None:
            with lock:
                if col_attr == "_SETTLED_TIMERS":
                    for _, tm in list(coll.values()):
                        with contextlib.suppress(Exception):
                            tm.cancel()
                coll.clear()


class _FakeCtx:
    """Thread-safe PluginContext that mirrors the host hook/command registration surface."""

    def __init__(self, cwd: Path, config: dict | None = None):
        self._cwd = str(cwd)
        self.config = dict(config or {"claims_enforce": "refuse", "activation_mode": "dynamic"})
        self._lock = threading.Lock()
        self.tools: list[dict] = []
        self.hooks: dict[str, object] = {}
        self.commands: dict[str, dict] = {}
        self.skills: dict[str, object] = {}
        self.prompt_sections: dict[str, object] = {}
        self.delegation_providers: list[object] = []
        self.injected: list[tuple[str, str]] = []
        self.dispatched: list[tuple[str, dict]] = []

    def get_config(self, key: str, default=None):
        return self.config.get(key, default)

    def session_cwd(self) -> str:
        return self._cwd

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
        pass

    def inject_message(self, content, *, session_key=""):
        with self._lock:
            self.injected.append((session_key, content))
        return True

    def dispatch_tool(self, name, args=None, *, session_id=""):
        if name in tools.TOOL_HANDLERS:
            return tools.TOOL_HANDLERS[name](dict(args or {}), session_id=session_id)
        return json.dumps({"ok": False, "error": f"unknown tool {name}"})


@pytest.fixture
def cold_env(tmp_path, monkeypatch):
    """Real partitioned environment rooted in HERMES_HOME=tmp_path (no DB override patching)."""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)
    monkeypatch.delenv("HERMES_SESSION_KEY", raising=False)
    monkeypatch.delenv("HERMES_SESSION_ID", raising=False)
    ws_dir = tmp_path / "workspace"
    ws_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(ws_dir)

    _clear_all_runtime_state()
    loop_driver.reset_runtime_for_start()
    ctx = _FakeCtx(cwd=ws_dir)
    init.register(ctx)
    tools.set_ctx(ctx)

    yield tmp_path, ws_dir, ctx

    _clear_all_runtime_state()
    loop_driver.shutdown_runtime()
    loop_driver.reset_runtime_for_start()
    tools.set_ctx(None)
    init._PLUGIN_CTX = None
    bus.close_and_checkpoint()


def _open_scope(ctx: _FakeCtx, session_id: str, scope_id: str, goal: str) -> str:
    raw = tools.hive_scope({"action": "open", "scope_id": scope_id, "goal": goal}, session_id=session_id)
    payload = json.loads(raw)
    assert payload["ok"] is True, payload
    ctx.hooks["post_tool_call"](
        tool_name="hive_scope",
        args={"action": "open", "scope_id": scope_id, "goal": goal},
        result=raw,
        status="ok",
        session_id=session_id,
    )
    return str(payload["scope_id"])


def _arm(ctx: _FakeCtx, session_id: str, message: str = "Use a swarm and delegate the build.") -> None:
    ctx.hooks["pre_llm_call"](session_id=session_id, platform="desktop", user_message=message)
    assert init._is_user_armed(session_id) is True


def test_rotated_primary_compaction_keeps_scope_and_gates(cold_env, monkeypatch):
    tmp_path, ws_dir, ctx = cold_env
    old_sid = "sess_cold08_primary_old"
    new_sid = "sess_cold08_primary_new"
    scope_id = "sw-cold08-rotated"

    assert _open_scope(ctx, old_sid, scope_id, "Rotate a context compaction safely") == scope_id
    _arm(ctx, old_sid)

    # Pre-compaction control: the armed Primary cannot mutate inside its open scope.
    pre_old = ctx.hooks["pre_tool_call"](
        tool_name="write_file",
        args={"path": str(ws_dir / "solo_before.py"), "content": "x=1\n"},
        session_id=old_sid,
    )
    assert isinstance(pre_old, dict) and pre_old.get("action") == "block"

    # Host delivers the rotated commit exactly like agent/compaction_events.py::_fire_for.
    ctx.hooks["post_compaction"](
        session_id=new_sid,
        old_session_id=old_sid,
        kind="auto",
        reason="token_limit",
        before_tokens=180000,
        after_tokens=40000,
        messages_removed=120,
    )

    # 1) The compaction digest must be queued for the LIVE session, not only the old one.
    with init._REARM_LOCK:
        assert new_sid in init._REARM, "rearm digest was not queued for the rotated session"
        assert old_sid in init._REARM
        assert "Context summary after compaction" in init._REARM[new_sid][1]
    digest = ctx.hooks["pre_llm_call"](session_id=new_sid, platform="desktop", user_message="Continue.")
    assert isinstance(digest, dict), "rotated session received no compaction digest"
    assert "Context summary after compaction" in digest["context"]

    # 2) Scope resolution follows alias + durable lineage for the new tip.
    assert init._tip_alias_get(new_sid) == old_sid
    route = bus.lineage_resolve(new_sid, base_db_path=bus.db_path())
    assert isinstance(route, dict) and route.get("scope_id") == scope_id, route

    status = json.loads(tools.hive_scope({"action": "status"}, session_id=new_sid))
    assert status["ok"] is True, status
    assert status["scope_id"] == scope_id

    post = json.loads(tools.hive_post({"to": "coordinator", "message": "Compaction check-in."}, session_id=new_sid))
    assert post["ok"] is True, post

    # 3) Gates fail closed for the rotated Primary (block, never None).
    for tool_name, tool_args in (
        ("write_file", {"path": str(ws_dir / "solo_after.py"), "content": "print(1)\n"}),
        ("delegate_task", {"goal": "Build it myself"}),
        ("terminal", {"command": "pytest -q"}),
    ):
        blocked = ctx.hooks["pre_tool_call"](tool_name=tool_name, args=tool_args, session_id=new_sid)
        assert isinstance(blocked, dict) and blocked.get("action") == "block", (tool_name, blocked)
        assert "Vision-Only Primary" in blocked["message"]

    # Read-only inspection stays available to the rotated Primary.
    assert (
        ctx.hooks["pre_tool_call"](
            tool_name="read_file", args={"path": str(ws_dir / "README.md")}, session_id=new_sid
        )
        is None
    )


def test_rotated_member_compaction_resolves_scope_via_roster_tip(cold_env):
    """The roster member path: the new tip resolves through roster.tip_session_id + lineage."""
    _, _, ctx = cold_env
    owner_sid = "sess_cold08_owner"
    member_old = "sess_cold08_coder_old"
    member_new = "sess_cold08_coder_new"
    scope_id = "sw-cold08-member"

    assert _open_scope(ctx, owner_sid, scope_id, "Member compaction") == scope_id
    conn = bus.connect(bus.db_path_for_owner(owner_sid))
    try:
        bus.roster_upsert(
            conn,
            scope_id,
            member_old,
            role_name="coder",
            role_profile="coder",
            parent_session=owner_sid,
        )
    finally:
        bus.close_pooled(bus.db_path_for_owner(owner_sid))

    init.mark_swarm_opt_in(member_old, user_armed=True)
    ctx.hooks["post_compaction"](session_id=member_new, old_session_id=member_old, kind="auto", reason="token_limit")

    status = json.loads(tools.hive_scope({"action": "status"}, session_id=member_new))
    assert status["ok"] is True, status
    assert status["scope_id"] == scope_id
    with init._REARM_LOCK:
        assert member_new in init._REARM


def test_armed_session_without_scope_fails_closed_and_unblocks_after_close(cold_env):
    _, ws_dir, ctx = cold_env
    sid = "sess_cold08_unbound"

    # Armed, nothing opened yet: mutations must not be allowed to slip through.
    _arm(ctx, sid, "Please use a swarm to build the settings page.")

    for tool_name, tool_args in (
        ("write_file", {"path": str(ws_dir / "unbound.py"), "content": "x=1\n"}),
        ("delegate_task", {"goal": "Do it alone"}),
        ("terminal", {"command": "python -m http.server 8080"}),
    ):
        blocked = ctx.hooks["pre_tool_call"](tool_name=tool_name, args=tool_args, session_id=sid)
        assert isinstance(blocked, dict) and blocked.get("action") == "block", (tool_name, blocked)
        assert "Vision-Only Primary" in blocked["message"]
        assert "fail-closed" in blocked["message"]

    # Reads and read-only shells are not collateral damage.
    assert ctx.hooks["pre_tool_call"](tool_name="read_file", args={"path": str(ws_dir / "README.md")}, session_id=sid) is None
    assert ctx.hooks["pre_tool_call"](tool_name="terminal", args={"command": "git status"}, session_id=sid) is None

    # A closed scope is "ended", not "unbound": the normal post-close Primary unlock still applies.
    scope_id = "sw-cold08-unbound"
    assert _open_scope(ctx, sid, scope_id, "Open then close") == scope_id
    close_raw = tools.hive_scope({"action": "close", "scope_id": scope_id, "summary": "done", "force": True}, session_id=sid)
    assert json.loads(close_raw)["ok"] is True
    ctx.hooks["post_tool_call"](
        tool_name="hive_scope",
        args={"action": "close", "scope_id": scope_id},
        result=close_raw,
        status="ok",
        session_id=sid,
    )
    assert init._resolve_scope_for_session(init._open_hook_conn(sid)[0], sid) is None
    assert (
        ctx.hooks["pre_tool_call"](
            tool_name="write_file", args={"path": str(ws_dir / "after_close.py"), "content": "ok=1\n"}, session_id=sid
        )
        is None
    )


def test_scope_resolver_alias_and_closed_scope_contract(cold_env):
    """Contract: alias/lineage resolves the rotated tip; a closed scope never resolves as open-bound."""
    _, _, ctx = cold_env
    old_sid = "sess_cold08_contract_old"
    new_sid = "sess_cold08_contract_new"
    scope_id = "sw-cold08-contract"

    assert _open_scope(ctx, old_sid, scope_id, "Resolver contract") == scope_id
    ctx.hooks["post_compaction"](session_id=new_sid, old_session_id=old_sid, kind="auto", reason="token_limit")

    db_file = bus.db_path_for_owner(old_sid)
    conn = bus.connect(db_file)
    try:
        assert init._resolve_scope_for_session(conn, old_sid) == scope_id
        assert init._resolve_scope_for_session(conn, new_sid) == scope_id
        # Durable route only: drop the in-RAM tip alias (a fresh process has no alias map) and retry.
        init._tip_alias_clear(old_sid, new_sid)
        assert init._tip_alias_get(new_sid) == new_sid
        assert init._resolve_scope_for_session(conn, new_sid) == scope_id
        assert json.loads(tools.hive_scope({"action": "status"}, session_id=new_sid))["ok"] is True
        # Unknown sessions that share no alias/lineage route must stay unresolved.
        assert init._resolve_scope_for_session(conn, "sess_cold08_unknown") is None

        raw_close = tools.hive_scope({"action": "close", "scope_id": scope_id, "summary": "done", "force": True}, session_id=old_sid)
        assert json.loads(raw_close)["ok"] is True
        # Scope close checkpoints the partition DB, so re-open before asserting on the rows.
        bus.close_pooled(db_file)
        conn = bus.connect(db_file)
        assert init._resolve_scope_for_session(conn, old_sid) is None
        assert init._resolve_scope_for_session(conn, new_sid) is None
        # Any-state route still recognizes the binding so fail-closed logic can tell ended from unbound.
        assert init._resolve_scope_for_session_any_state(conn, new_sid) == scope_id
    finally:
        bus.close_pooled(db_file)
