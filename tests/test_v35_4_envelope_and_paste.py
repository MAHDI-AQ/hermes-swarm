"""v0.35.4 Lane 1 regression tests — stringified tool_call.calls recovery & composer-paste Turn-1 orientation.

Covers:
1. Conservative structural recovery of stringified ``tool_call.calls`` with 1..2 dropped outer
   closing delimiters (``]`` / ``}``), respecting JSON string literals and escapes, without
   guessing or mutating truncated content.
2. Exact, actionable diagnostics when ``tool_call.calls`` is an unrepairable malformed JSON string
   (never misleadingly claiming "Empty or incomplete ... likely truncated").
3. End-to-end ``pre_tool_call`` flow: repaired payloads pass with ``{"action": "modify", "args": ...}``
   and remain subject to all downstream guards (e.g., Vision-Only Primary write blocking).
4. Concise, domain-agnostic Turn-1 Primary launch orientation on composer-pasted ``/swarm`` openers
   (one-shot, suppressed when a scope is already open or the slash-command rewrite is present,
   zero overhead on cold non-swarm chats and worker/subagent seats).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from _kit import load

bus = load("bus")
init = load("__init__")
opt_in = load("_hooks.opt_in")
pre_llm = load("_hooks.pre_llm")
pre_tool = load("_hooks.pre_tool")
radix = load("_runner.packets.radix")


class _FakeCtx:
    def __init__(self, cwd: str = "") -> None:
        self._cwd = cwd
        self.config: dict[str, Any] = {}
        self.tools: list[dict[str, Any]] = []
        self.hooks: dict[str, Any] = {}
        self.commands: dict[str, dict[str, Any]] = {}
        self.skills: dict[str, Any] = {}
        self.prompt_sections: dict[str, dict[str, Any]] = {}
        self.delegation_providers: list[Any] = []

    def get_config(self, key: str, default: Any = None) -> Any:
        return self.config.get(key, default)

    def session_cwd(self) -> str:
        return self._cwd

    def register_tool(self, *, name: str, toolset: str, schema: Any, handler: Any, defer: str = "auto") -> None:
        self.tools.append({"name": name, "toolset": toolset, "schema": schema, "handler": handler, "defer": defer})

    def register_hook(self, name: str, fn: Any) -> None:
        self.hooks[name] = fn

    def register_command(self, name: str, fn: Any, **kwargs: Any) -> None:
        self.commands[name] = {"fn": fn, **kwargs}

    def register_skill(self, name: str, path: Any, **kwargs: Any) -> None:
        self.skills[name] = path

    def register_system_prompt_section(self, name: str, fn: Any, **kwargs: Any) -> None:
        self.prompt_sections[name] = {"fn": fn, **kwargs}

    def register_delegation_provider(self, provider: Any) -> None:
        self.delegation_providers.append(provider)

    def on_unload(self, fn: Any) -> None:
        pass


def _clear_hook_state() -> None:
    with init._OPT_IN_LOCK:
        init._LIVE_LLM_SESSIONS.clear()
        init._SWARM_OPT_IN_SESSIONS.clear()
        init._SLASH_OPT_IN_SESSIONS.clear()
        init._OPT_OUT_SESSIONS.clear()
        init._TURN_STATUS_ONLY_SESSIONS.clear()
        init._STICKY_PROMPT_MODE.clear()
        init._KNOWN_COLD_SESSIONS.clear()
    with init._ROLE_HINT_LOCK:
        init._ROLE_HINT_QUEUE.clear()
    with init._TITLED_PASTE_LOCK:
        init._TITLED_PASTE_SESSIONS.clear()


@pytest.fixture
def hook_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    home = tmp_path / "hermes-home"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)
    monkeypatch.delenv("HERMES_SWARM_DB", raising=False)
    _clear_hook_state()
    ctx = _FakeCtx(cwd=str(tmp_path))
    init.register(ctx)
    yield tmp_path, ctx
    _clear_hook_state()
    pre_llm._set_host_tool_defer_support(True)
    init._PLUGIN_CTX = None


# ── 1. Stringified tool_call.calls structural repair ─────────────────────────


def test_repair_dropped_closing_bracket_on_large_hive_scope_launch(hook_env):
    """Live replay (sw-7fd7a4dd4c): large stringified hive_scope launch missing trailing `]`."""
    _, ctx = hook_env
    sid = "sess-v354-launch-repair"
    init.mark_swarm_opt_in(sid, slash_or_skill=True, user_armed=True)

    valid_calls = [
        {
            "name": "hive_scope",
            "arguments": {
                "action": "launch",
                "goal": 'Build a multi-module service with quotes \\"ok\\" and brackets [a]{b}',
                "steps": [
                    {
                        "name": "contract",
                        "role": "architect",
                        "objective": 'Define shared interfaces (including "[v1]" and "{schema}")',
                        "paths": ["docs/CONTRACT.md", "src/types.py"],
                        "depends_on_indices": [],
                    },
                    {
                        "name": "core",
                        "role": "coder",
                        "objective": "Implement core runtime module",
                        "paths": ["src/core.py"],
                        "depends_on_indices": [0],
                    },
                    {
                        "name": "qa",
                        "role": "verifier",
                        "objective": "Verify end-to-end behavior",
                        "review_paths": ["src/core.py", "src/types.py"],
                        "depends_on_indices": [0, 1],
                    },
                ],
            },
        }
    ]
    serialized = json.dumps(valid_calls)
    assert serialized.endswith("}]}}]")
    dropped_one = serialized[:-1]  # ends with `...}]}}` (missing final `]`)

    parsed, was_repaired, err = opt_in._parse_or_repair_json_calls(dropped_one)
    assert was_repaired is True
    assert err == ""
    assert parsed == valid_calls

    assert pre_tool._is_empty_tool_call_payload({"calls": dropped_one}) is False
    assert opt_in._iter_wrapped_tool_calls("tool_call", {"calls": dropped_one}) == [
        ("hive_scope", valid_calls[0]["arguments"])
    ]

    repaired_env = pre_tool._maybe_repair_tool_call_envelope({"calls": dropped_one}, session_id=sid)
    assert repaired_env == {"calls": valid_calls}

    # Flows cleanly through pre_tool_call with action="modify" (never falsely blocked!).
    hook_res = ctx.hooks["pre_tool_call"](
        tool_name="tool_call",
        args={"calls": dropped_one},
        session_id=sid,
    )
    assert isinstance(hook_res, dict)
    assert hook_res.get("action") == "modify"
    assert hook_res.get("args") == {"calls": valid_calls}


@pytest.mark.parametrize(
    ("raw_str", "expected_calls"),
    [
        # 2 dropped outer delimiters (`}]`) in LIFO order
        (
            '[{"name": "hive_scope", "arguments": {"action": "status"}',
            [{"name": "hive_scope", "arguments": {"action": "status"}}],
        ),
        # Single-object string missing 1 outer `}`
        (
            '{"name": "hive_post", "arguments": {"to": "coordinator", "message": "ready"}',
            [{"name": "hive_post", "arguments": {"to": "coordinator", "message": "ready"}}],
        ),
        # Multi-call array missing trailing `]`
        (
            '[{"name": "hive_post", "arguments": {"to": "coordinator", "message": "hi"}}, '
            '{"name": "hive_inbox", "arguments": {}}',
            [
                {"name": "hive_post", "arguments": {"to": "coordinator", "message": "hi"}},
                {"name": "hive_inbox", "arguments": {}},
            ],
        ),
        # Escaped backslash before quote + brackets inside string literal
        (
            '[{"tool": "hive_post", "args": {"to": "lead", "message": "path C:\\\\dir\\\\ [1] {2} \\"q\\""}}',
            [{"name": "hive_post", "arguments": {"to": "lead", "message": 'path C:\\dir\\ [1] {2} "q"'}}],
        ),
        # OpenAI function wrapper with stringified JSON arguments
        (
            '[{"function": {"name": "hive_scope", "arguments": "{\\"action\\": \\"status\\"}"}}',
            [{"name": "hive_scope", "arguments": {"action": "status"}}],
        ),
        # Flat kwargs without explicit `arguments` dict
        (
            '[{"tool_name": "hive_scope", "action": "status"}',
            [{"name": "hive_scope", "arguments": {"action": "status"}}],
        ),
    ],
)
def test_repair_valid_outer_delimiter_variants(hook_env, raw_str: str, expected_calls: list[dict[str, Any]]):
    _, ctx = hook_env
    sid = "sess-v354-variants"
    init.mark_swarm_opt_in(sid, slash_or_skill=True, user_armed=True)

    repaired = pre_tool._maybe_repair_tool_call_envelope({"calls": raw_str}, session_id=sid)
    assert repaired == {"calls": expected_calls}

    res = ctx.hooks["pre_tool_call"](tool_name="tool_call", args={"calls": raw_str}, session_id=sid)
    assert res == {"action": "modify", "args": {"calls": expected_calls}}


def test_repair_nested_arguments_calls_string_missing_bracket(hook_env):
    _, _ = hook_env
    sid = "sess-v354-nested"
    init.mark_swarm_opt_in(sid, slash_or_skill=True, user_armed=True)

    nested_broken = '[{"name": "hive_post", "args": {"to": "@coordinator", "message": "done"}}'
    repaired = pre_tool._maybe_repair_tool_call_envelope({"arguments": {"calls": nested_broken}}, session_id=sid)
    assert repaired == {"calls": [{"name": "hive_post", "arguments": {"to": "@coordinator", "message": "done"}}]}


@pytest.mark.parametrize(
    "bad_calls",
    [
        # Truncated mid-string literal (in_string == True)
        '[{"name": "hive_scope", "arguments": {"action": "launch", "goal": "Build an API that',
        # Truncated right after escaped backslash inside string
        '[{"name": "hive_scope", "arguments": {"goal": "trailing\\',
        # 3 unclosed delimiters (truncated inside arguments dict)
        '[{"name": "hive_scope", "arguments": {"action": "launch", "goal": "ok"',
        # 4 unclosed delimiters (truncated inside steps array)
        '[{"name": "hive_scope", "arguments": {"action": "launch", "steps": [{"name": "a"}]',
        # Structural mismatch (`[}`)
        '[{"name": "hive_scope", "arguments": {"action": "status"}}}',
        # Extra closing bracket
        '[{"name": "hive_scope", "arguments": {"action": "status"}}]]',
        # Truncated after name with NO arguments and NO flat kwargs
        '[{"name": "hive_scope"',
        # Second item in array truncated after name with NO arguments
        '[{"name": "hive_post", "arguments": {"to": "lead", "message": "ok"}}, {"name": "hive_scope"',
        # Non-mapping arguments
        '[{"name": "hive_scope", "arguments": [1, 2, 3]}',
        '[{"name": "hive_scope", "arguments": "not-json-object"}',
        # Non-string / empty tool name
        '[{"name": "", "arguments": {"action": "status"}}',
        '[{"name": 123, "arguments": {"action": "status"}}',
        # Trailing comma before dropped closer
        '[{"name": "hive_scope", "arguments": {"action": "status"}},',
        # Empty structural fragments
        "[",
        "{",
        "[{",
        # Completely corrupt non-JSON
        "hive_scope(action='launch')",
    ],
)
def test_conservative_reject_never_guesses_corrupt_or_truncated_calls(bad_calls: str):
    parsed, was_repaired, err = opt_in._parse_or_repair_json_calls(bad_calls)
    assert parsed is None, f"Should reject {bad_calls!r}, got {parsed!r}"
    assert was_repaired is False
    assert err != ""
    assert pre_tool._is_empty_tool_call_payload({"calls": bad_calls}) is True


def test_malformed_calls_string_returns_exact_diagnostic_not_empty_truncated(hook_env):
    """Unrepairable stringified calls gets an exact JSON-string diagnostic, never 'Empty or incomplete'."""
    _, ctx = hook_env
    sid = "sess-v354-diag"
    init.mark_swarm_opt_in(sid, slash_or_skill=True, user_armed=True)

    # 1. Truncated mid-string literal
    mid_string = '[{"name": "hive_scope", "arguments": {"action": "launch", "goal": "Build analytics'
    blk = ctx.hooks["pre_tool_call"](tool_name="tool_call", args={"calls": mid_string}, session_id=sid)
    assert isinstance(blk, dict) and blk.get("action") == "block"
    msg = str(blk.get("message") or blk.get("reason") or "")
    assert "empty or incomplete" not in msg.lower()
    assert "likely truncated" not in msg.lower()
    assert "json string" in msg.lower()
    assert "raw json array" in msg.lower()
    assert "unterminated string" in msg.lower()

    # 2. JSON primitive encoded as string (e.g. `"hive_scope"`)
    blk_prim = ctx.hooks["pre_tool_call"](tool_name="tool_call", args={"calls": '"hive_scope"'}, session_id=sid)
    assert isinstance(blk_prim, dict) and blk_prim.get("action") == "block"
    msg_prim = str(blk_prim.get("message") or blk_prim.get("reason") or "")
    assert "empty or incomplete" not in msg_prim.lower()
    assert "raw json array" in msg_prim.lower()

    # 3. Truly empty payload still gets the empty-payload block message
    blk_empty = ctx.hooks["pre_tool_call"](tool_name="tool_call", args={}, session_id=sid)
    assert isinstance(blk_empty, dict) and blk_empty.get("action") == "block"
    msg_empty = str(blk_empty.get("message") or blk_empty.get("reason") or "")
    assert "empty or incomplete" in msg_empty.lower()

    # 4. Cold non-swarm session passes untouched (zero interference)
    assert ctx.hooks["pre_tool_call"](
        tool_name="tool_call", args={"calls": mid_string}, session_id="sess-cold-untouched"
    ) is None


def test_repaired_mutating_tool_still_enforces_primary_guard(hook_env):
    """Repairing a stringified call never bypasses Vision-Only Primary write blocks."""
    _, ctx = hook_env
    sid = "sess-v354-guard"
    init.mark_swarm_opt_in(sid, slash_or_skill=True, user_armed=True)

    broken_write = '[{"name": "write_file", "arguments": {"path": "app.py", "content": "print(1)"}'
    res = ctx.hooks["pre_tool_call"](tool_name="tool_call", args={"calls": broken_write}, session_id=sid)
    assert isinstance(res, dict) and res.get("action") == "block"


# ── 2. Composer-pasted /swarm Turn-1 orientation ─────────────────────────────


def _make_composer_paste(body: str, *, folder: str = "composer-pastes", prefix: str = "") -> str:
    ref = f"C:/Users/example/AppData/Local/hermes/{folder}/pasted_content_2026-12-22_01.txt"
    lead = f"{prefix}@file:{ref}" if prefix else f"@file:{ref}"
    return (
        f"{lead}\n\n"
        "--- Attached Context ---\n"
        f"📄 @file:{ref} (320 tokens)\n"
        "```txt\n"
        f"{body}\n"
        "```\n"
    )


@pytest.mark.parametrize("folder", ["composer-pastes", "attachments"])
def test_composer_paste_swarm_turn1_injects_concise_launch_orientation_once(hook_env, folder: str):
    _, ctx = hook_env
    sid = f"sess-v354-paste-{folder}"
    paste_msg = _make_composer_paste(
        "/swarm Research competitor pricing models, synthesize a comparison report, and audit citations",
        folder=folder,
    )

    assert opt_in._is_composer_paste_swarm_opt_in(paste_msg) is True

    # Turn 1 (no DB / no open scope yet): arms Primary and injects concise launch orientation inline.
    out1 = ctx.hooks["pre_llm_call"](session_id=sid, platform="desktop", user_message=paste_msg)
    assert isinstance(out1, dict) and "context" in out1
    ctx_txt = str(out1["context"])
    assert init._is_user_armed(sid) is True
    assert init._SWARM_ARMED_HINT in ctx_txt
    assert 'hive_scope(action="launch"' in ctx_txt
    assert "steps=[" in ctx_txt
    assert "parallel specialist" in ctx_txt.lower()
    assert "skill_view" in ctx_txt and "tool_describe" in ctx_txt
    assert len(ctx_txt) < 1200  # concise

    # Domain-agnostic check: zero game/code-only hardcoding
    low = ctx_txt.lower()
    for word in ("pinball", "arcade", "game", "webgl", "canvas"):
        assert word not in low

    # Turn 2 on the same session: one-shot, zero repeat!
    out2 = ctx.hooks["pre_llm_call"](session_id=sid, platform="desktop", user_message="Proceed with the plan.")
    assert out2 is None


def test_composer_paste_orientation_suppressed_when_scope_already_open(hook_env, monkeypatch: pytest.MonkeyPatch):
    tmp_path, ctx = hook_env
    db = tmp_path / "swarm.db"
    monkeypatch.setenv("HERMES_SWARM_DB_PATH", str(db))
    conn = bus.connect(db)
    try:
        sid = "sess-v354-already-open"
        bus.scope_open(
            conn,
            root_swarm_id="sw-open-1",
            owner_session=sid,
            tier="B",
            vision_anchor={"goal": "Existing mission"},
            scope_id="sw-open-1",
            loop_spec={"project_root": str(tmp_path), "explicit_opt_in": True},
        )
        paste_msg = _make_composer_paste("/swarm Launch another task")
        out = ctx.hooks["pre_llm_call"](session_id=sid, platform="desktop", user_message=paste_msg)
        ctx_txt = str((out or {}).get("context") or "")
        assert 'hive_scope(action="launch"' not in ctx_txt

        # When only a closed scope exists in the DB, a fresh composer-paste session still receives orientation.
        sid_closed = "sess-v354-after-closed"
        bus.scope_open(
            conn,
            root_swarm_id="sw-closed-1",
            owner_session=sid_closed,
            tier="B",
            vision_anchor={"goal": "Prior completed mission"},
            scope_id="sw-closed-1",
            loop_spec={"project_root": str(tmp_path), "explicit_opt_in": True},
        )
        bus.scope_close(conn, "sw-closed-1", summary="done")
        out_after = ctx.hooks["pre_llm_call"](session_id=sid_closed, platform="desktop", user_message=paste_msg)
        assert isinstance(out_after, dict)
        assert 'hive_scope(action="launch"' in str(out_after.get("context") or "")
    finally:
        bus.close_pooled(db)


def test_composer_paste_orientation_not_injected_when_slash_rewrite_or_direct_slash_present(hook_env):
    _, ctx = hook_env

    # 1. Message already rewritten by `/swarm` slash command handler
    rewritten_msg = (
        "Build observability pipeline\n\n"
        "<workspace_facts>\nauto-sized in Python at launch\n</workspace_facts>\n\n"
        "[System note: /swarm armed — Primary cognitive dispatch]\n"
        "You are Primary. Launch immediately on Turn 1 with ONE call:\n"
        + _make_composer_paste("/swarm Build observability pipeline")
    )
    assert opt_in._is_composer_paste_swarm_opt_in(rewritten_msg) is False

    # 2. Direct `/swarm ...` slash command in user body (no paste bypass)
    direct_cmd = "/swarm Build observability pipeline"
    assert opt_in._is_composer_paste_swarm_opt_in(direct_cmd) is False
    out_direct = ctx.hooks["pre_llm_call"](
        session_id="sess-v354-direct-slash", platform="desktop", user_message=direct_cmd
    )
    assert out_direct is None


def test_composer_paste_stock_host_defer_hint_appended_when_sticky_frozen_off(hook_env):
    _, ctx = hook_env
    sid = "sess-v354-stock-defer"
    pre_llm._set_host_tool_defer_support(False)
    # Simulate cold Turn 1 freezing _system_prompt_section to "" before Turn 2 composer paste
    assert pre_llm._system_prompt_section({"platform": "desktop", "session_id": sid}) == ""
    paste_msg = _make_composer_paste("/swarm Draft quarterly architecture RFC")
    out = ctx.hooks["pre_llm_call"](session_id=sid, platform="desktop", user_message=paste_msg)
    assert isinstance(out, dict)
    ctx_txt = str(out.get("context") or "")
    assert 'hive_scope(action="launch"' in ctx_txt
    assert pre_llm._HOST_DEFERRED_HIVE_HINT in ctx_txt


def test_non_swarm_and_subagent_and_stratum0_stay_100_percent_untouched(hook_env):
    _, ctx = hook_env

    # 1. Ordinary chat
    assert ctx.hooks["pre_llm_call"](
        session_id="sess-v354-cold", platform="desktop", user_message="Summarize RFC 9110 caching headers"
    ) is None

    # 2. Composer paste WITHOUT `/swarm`
    plain_paste = _make_composer_paste("Please review this architecture memo and list three risks.")
    assert opt_in._is_composer_paste_swarm_opt_in(plain_paste) is False
    assert ctx.hooks["pre_llm_call"](
        session_id="sess-v354-plain-paste", platform="desktop", user_message=plain_paste
    ) is None

    # 3. Non-paste @file attachment containing `/swarm`
    readme_msg = (
        "@file:README.md\n\n"
        "--- Attached Context ---\n"
        "📄 @file:README.md (40 tokens)\n"
        "```\n/swarm Example usage in docs\n```\n"
    )
    assert opt_in._is_composer_paste_swarm_opt_in(readme_msg) is False
    assert ctx.hooks["pre_llm_call"](
        session_id="sess-v354-readme", platform="desktop", user_message=readme_msg
    ) is None

    # 4. Outer negation blocks arming and orientation
    neg_paste = _make_composer_paste("/swarm Build tool", prefix="Do not use a swarm for this. ")
    assert opt_in._is_composer_paste_swarm_opt_in(neg_paste) is False
    assert ctx.hooks["pre_llm_call"](
        session_id="sess-v354-neg", platform="desktop", user_message=neg_paste
    ) is None

    # 5. Subagent / worker seat receives zero injection even if message contains a composer paste
    paste_msg = _make_composer_paste("/swarm Build tool")
    assert ctx.hooks["pre_llm_call"](
        session_id="sess-v354-worker", platform="subagent", user_message=paste_msg
    ) is None

    # 6. Stratum-0 remains untouched and non-empty
    s0 = radix.stratum0_block(include_schemas=False)
    assert s0 and "composer-pastes" not in s0.lower()
