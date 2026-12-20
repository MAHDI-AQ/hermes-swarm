"""v25.1 plugin-only core independence: Primary hive_* access on a stock Hermes host.

Proves hermes-swarm needs zero dependency on the uncommitted hermes-agent ``defer=`` core patch:

1. A legacy ctx whose ``register_tool`` has no ``defer`` parameter still registers exactly the
   9 public ``hive_*`` tools (plain registration, no monkeypatching, no core imports).
2. That legacy ctx's captured session prompt carries the one-hop ``tool_call`` instruction for an
   armed swarm Primary and never instructs ``tool_search``.
3. A defer-aware ctx still receives ``defer="never"`` and gets no fallback instruction.
4. Cold/non-armed sessions (and subagents) get no fallback instruction at all.
"""

from __future__ import annotations

import json
import re

import pytest
from _kit import load

init = load("__init__")
hooks = load("hooks")

EXPECTED_HIVE_TOOLS = {
    "hive_submit",
    "hive_inbox",
    "hive_post",
    "hive_memory",
    "hive_artifact",
    "hive_task",
    "hive_review",
    "hive_scope",
    "hive_spawn",
}

HOST_DEFER_SECTION = "hermes-swarm-host-defer"


class _LegacyCoreCtx:
    """Stock-host ctx: ``register_tool`` accepts no ``defer`` keyword (no core patch)."""

    def __init__(self, cwd: str):
        self._cwd = cwd
        self.config: dict = {"claims_enforce": "refuse", "activation_mode": "dynamic"}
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
        self.injected.append((session_key, content))
        return True

    def dispatch_tool(self, name, args=None, *, session_id=""):
        payload = dict(args or {})
        self.dispatched.append((name, payload))
        for entry in self.tools:
            if entry["name"] == name:
                return entry["handler"](payload, session_id=session_id)
        return json.dumps({"ok": False, "error": f"unknown tool {name}"})


class _DeferCoreCtx(_LegacyCoreCtx):
    """Patched-host ctx: ``register_tool`` advertises the generic ``defer`` parameter."""

    def register_tool(self, *, name, toolset, schema, handler, defer="auto"):
        self.tools.append(
            {"name": name, "toolset": toolset, "schema": schema, "handler": handler, "defer": defer}
        )


@pytest.fixture(autouse=True)
def _restore_host_defer_support():
    """Never leak a legacy-host flag into other test modules sharing the loaded plugin."""
    try:
        yield
    finally:
        hooks._set_host_tool_defer_support(True)


@pytest.fixture
def v25_env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)
    ws_dir = tmp_path / "workspace"
    ws_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(ws_dir)
    yield ws_dir


def _registered_names(ctx) -> set[str]:
    return {str(entry["name"]) for entry in ctx.tools}


def _render_prompt(ctx, session_id: str, platform: str = "desktop") -> str:
    """Render every registered system prompt section the way core composes the session prompt."""
    info = {"platform": platform, "session_id": session_id}
    parts = []
    for fn in ctx.prompt_sections.values():
        rendered = fn(info) if callable(fn) else str(fn or "")
        if rendered:
            parts.append(str(rendered))
    return "\n\n".join(parts)


def _arm_via_pre_llm(ctx, session_id: str) -> None:
    ctx.hooks["pre_llm_call"](
        session_id=session_id, platform="desktop", user_message="/swarm build an interactive studio app"
    )


def _assert_no_positive_tool_search_instruction(text: str) -> None:
    """Any mention of tool_search must be an explicit prohibition, never an instruction."""
    for sentence in re.split(r"(?<=[.!?])\s+", text):
        if "tool_search" not in sentence.lower():
            continue
        assert re.search(r"\b(?:not|never|no)\b", sentence, re.IGNORECASE), (
            f"prompt instructs tool_search instead of forbidding it: {sentence!r}"
        )


def test_legacy_host_ctx_registers_all_nine_hive_tools_without_defer(v25_env):
    ctx = _LegacyCoreCtx(str(v25_env))
    init.register(ctx)

    assert _registered_names(ctx) == EXPECTED_HIVE_TOOLS
    assert len(ctx.tools) == 9
    for entry in ctx.tools:
        assert "defer" not in entry, entry["name"]
        assert entry["handler"] is not None
        assert entry["toolset"] and isinstance(entry["schema"], dict)

    # The /swarm entry point is unchanged on stock hosts.
    assert "swarm" in ctx.commands


def test_legacy_host_armed_prompt_has_one_hop_tool_call_instruction(v25_env):
    ctx = _LegacyCoreCtx(str(v25_env))
    init.register(ctx)

    sid = "sess_v25_legacy_armed"
    _arm_via_pre_llm(ctx, sid)
    assert init._is_user_armed(sid) is True

    prompt = _render_prompt(ctx, sid)

    # Primary still gets the Vision-Only root prompt...
    assert init._ROOT_PROMPT_PREFIX in prompt
    # ...plus the stock-host fallback telling it how to reach deferred hive_* tools.
    assert HOST_DEFER_SECTION in ctx.prompt_sections
    assert "deferred" in prompt.lower()
    assert re.search(r"one\s+`tool_call`\s+hop", prompt, re.IGNORECASE)
    assert "tool_call(calls=" in prompt
    assert "hive_scope" in prompt
    # The instruction forbids tool_search; it never tells Primary to run it first.
    assert "tool_search" in prompt.lower()
    _assert_no_positive_tool_search_instruction(prompt)
    # The hint stays inside the section's declared max_chars budget.
    assert len(hooks._HOST_DEFERRED_HIVE_HINT) <= 400


def test_legacy_host_cold_session_and_subagent_get_no_fallback_instruction(v25_env):
    ctx = _LegacyCoreCtx(str(v25_env))
    init.register(ctx)

    cold_sid = "sess_v25_legacy_cold"
    assert ctx.hooks["pre_llm_call"](session_id=cold_sid, platform="desktop", user_message="Write a helper script") is None
    cold_prompt = _render_prompt(ctx, cold_sid)
    assert cold_prompt == ""
    assert "deferred" not in cold_prompt.lower()
    assert "tool_call(calls=" not in cold_prompt

    # An armed session rendered for a subagent still must not carry Primary-only guidance.
    sub_sid = "sess_v25_legacy_sub"
    _arm_via_pre_llm(ctx, sub_sid)
    assert _render_prompt(ctx, sub_sid, platform="subagent") == ""


def test_defer_aware_host_keeps_never_defer_and_gets_no_fallback(v25_env):
    ctx = _DeferCoreCtx(str(v25_env))
    init.register(ctx)

    assert _registered_names(ctx) == EXPECTED_HIVE_TOOLS
    assert len(ctx.tools) == 9
    # v27 Wave 3.2 cold-chat diet: the cold entry door stays eager, the rest defer.
    eager = {entry["name"] for entry in ctx.tools if entry["defer"] == "never"}
    assert eager == {"hive_scope"}
    assert {entry["name"] for entry in ctx.tools} - eager == EXPECTED_HIVE_TOOLS - {"hive_scope"}

    # No fallback section when the host supports defer=never.
    assert HOST_DEFER_SECTION not in ctx.prompt_sections

    sid = "sess_v25_defer_armed"
    _arm_via_pre_llm(ctx, sid)
    prompt = _render_prompt(ctx, sid)
    assert prompt == init._ROOT_PROMPT_PREFIX
    assert "deferred" not in prompt.lower()
    assert "tool_call(calls=" not in prompt


def test_host_capability_follows_last_registration(v25_env):
    """The fallback tracks each host registration; it is never sticky across plugin reloads."""
    legacy = _LegacyCoreCtx(str(v25_env))
    init.register(legacy)
    sid = "sess_v25_reload"
    _arm_via_pre_llm(legacy, sid)
    assert HOST_DEFER_SECTION in legacy.prompt_sections
    assert "tool_call(calls=" in _render_prompt(legacy, sid)

    modern = _DeferCoreCtx(str(v25_env))
    init.register(modern)
    assert HOST_DEFER_SECTION not in modern.prompt_sections
    assert _render_prompt(modern, sid) == init._ROOT_PROMPT_PREFIX


# ---------------------------------------------------------------------------
# V25.1 mid-session delivery gap: the host freezes plugin prompt sections once
# per session, so a cold-started session that arms later can only be told about
# the one-hop hive_* rule through the role-hint channel.
# ---------------------------------------------------------------------------


def _frozen_cold_prompt(ctx, session_id: str) -> str:
    """Compose the session prompt once while cold, exactly like the host's frozen snapshot."""
    snapshot = _render_prompt(ctx, session_id)
    assert snapshot == ""
    with init._OPT_IN_LOCK:
        assert init._STICKY_PROMPT_MODE.get(session_id) is False
    return snapshot


def _context_text(out) -> str:
    assert isinstance(out, dict), out
    text = str(out.get("context") or "")
    assert text, out
    return text


def _assert_one_hop_instruction(text: str) -> None:
    assert "tool_call(calls=" in text, text
    assert "hive_scope" in text, text
    assert "tool_search" in text.lower(), text
    _assert_no_positive_tool_search_instruction(text)


def test_frozen_stock_host_skill_marker_arm_delivers_one_hop_hint_once(v25_env):
    ctx = _LegacyCoreCtx(str(v25_env))
    init.register(ctx)
    sid = "sess_v25_frozen_skill_marker"
    frozen = _frozen_cold_prompt(ctx, sid)

    out = ctx.hooks["pre_llm_call"](
        session_id=sid,
        platform="desktop",
        user_message="The user has invoked the 'swarm' skill\nBuild the studio app",
    )
    text = _context_text(out)
    assert init._is_user_armed(sid) is True
    _assert_one_hop_instruction(text)
    # The armed hint and the host note each appear exactly once.
    assert text.count(init._SWARM_ARMED_HINT) == 1, text
    assert text.count(hooks._HOST_DEFERRED_HIVE_HINT) == 1, text
    assert hooks._HOST_DEFERRED_HIVE_HINT not in frozen

    # The frozen snapshot is immutable: re-composing now still returns the cold text, which is
    # why the section could never have delivered the rule mid-session.
    assert _render_prompt(ctx, sid) == frozen

    # The role-hint channel drains, so the following turn carries no second copy.
    nxt = ctx.hooks["pre_llm_call"](session_id=sid, platform="desktop", user_message="Continue")
    assert hooks._HOST_DEFERRED_HIVE_HINT not in str((nxt or {}).get("context") or "")


def test_frozen_stock_host_swarm_command_arm_delivers_one_hop_hint_without_duplication(v25_env):
    ctx = _LegacyCoreCtx(str(v25_env))
    init.register(ctx)
    sid = "sess_v25_frozen_swarm_command"
    _frozen_cold_prompt(ctx, sid)

    reply = ctx.commands["swarm"]["fn"](
        "build an interactive studio app", session_key="key-v25-cmd", session_id=sid
    )
    assert "hermes-swarm" in reply.lower(), reply

    # The command armed and queued the hint; the hook fires for the very same arm (the injected
    # launch turn carries the slash text), and must not duplicate either line.
    out = ctx.hooks["pre_llm_call"](
        session_id=sid, platform="desktop", user_message="/swarm build an interactive studio app"
    )
    text = _context_text(out)
    _assert_one_hop_instruction(text)
    assert text.count(init._SWARM_ARMED_HINT) == 1, text
    assert text.count(hooks._HOST_DEFERRED_HIVE_HINT) == 1, text

    nxt = ctx.hooks["pre_llm_call"](session_id=sid, platform="desktop", user_message="Continue")
    assert hooks._HOST_DEFERRED_HIVE_HINT not in str((nxt or {}).get("context") or "")


def test_frozen_stock_host_swarm_goal_command_arm_delivers_one_hop_hint(v25_env):
    ctx = _LegacyCoreCtx(str(v25_env))
    init.register(ctx)
    sid = "sess_v25_frozen_swarm_goal"
    _frozen_cold_prompt(ctx, sid)

    reply = ctx.commands["swarm-goal"]["fn"](
        "ship a three-epoch campaign", session_key="key-v25-goal", session_id=sid
    )
    assert "campaign" in reply.lower(), reply

    out = ctx.hooks["pre_llm_call"](session_id=sid, platform="desktop", user_message="Keep going")
    text = _context_text(out)
    assert init._is_user_armed(sid) is True
    _assert_one_hop_instruction(text)
    assert text.count(init._SWARM_ARMED_HINT) == 1, text
    assert text.count(hooks._HOST_DEFERRED_HIVE_HINT) == 1, text

    # A repeated /swarm-goal on an already armed session must not stack another copy.
    ctx.commands["swarm-goal"]["fn"]("extend the campaign", session_id=sid)
    assert init._role_hint_take(sid) == ""


def test_frozen_defer_aware_host_gets_no_one_hop_hint(v25_env):
    ctx = _DeferCoreCtx(str(v25_env))
    init.register(ctx)
    assert HOST_DEFER_SECTION not in ctx.prompt_sections

    sid = "sess_v25_frozen_defer_skill_marker"
    _frozen_cold_prompt(ctx, sid)
    out = ctx.hooks["pre_llm_call"](
        session_id=sid,
        platform="desktop",
        user_message="The user has invoked the 'swarm' skill\nBuild the studio app",
    )
    text = _context_text(out)
    assert init._SWARM_ARMED_HINT in text
    assert hooks._HOST_DEFERRED_HIVE_HINT not in text
    assert "tool_call(calls=" not in text

    sid_cmd = "sess_v25_frozen_defer_cmd"
    _frozen_cold_prompt(ctx, sid_cmd)
    ctx.commands["swarm"]["fn"]("build an app", session_key="key-v25-defer", session_id=sid_cmd)
    out_cmd = ctx.hooks["pre_llm_call"](
        session_id=sid_cmd, platform="desktop", user_message="/swarm build an app"
    )
    text_cmd = str((out_cmd or {}).get("context") or "")
    assert init._SWARM_ARMED_HINT in text_cmd
    assert hooks._HOST_DEFERRED_HIVE_HINT not in text_cmd
    assert "tool_call(calls=" not in text_cmd


def test_frozen_stock_host_cold_session_gets_nothing(v25_env):
    ctx = _LegacyCoreCtx(str(v25_env))
    init.register(ctx)
    sid = "sess_v25_frozen_cold_only"
    _frozen_cold_prompt(ctx, sid)

    out = ctx.hooks["pre_llm_call"](
        session_id=sid, platform="desktop", user_message="Write a helper script for parsing logs"
    )
    assert out is None
    assert init._is_user_armed(sid) is False
    assert hooks._HOST_DEFERRED_HIVE_HINT not in str((out or {}).get("context") or "")
    # Nothing was queued for a later turn either.
    assert init._role_hint_take(sid) == ""

