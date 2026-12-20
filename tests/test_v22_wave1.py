"""v22 Wave 1 — entry, activation and record-write fixes.

One test per defect from docs/2026-12-10-sprint1-defects.md:
  A1  /swarm is registered and launches
  A2  reading the swarm skill never blocks tool use; only a user-armed session does
  A2b /swarm off disarms discovery + opt-in
  A3  opt-in phrase matching accepts real user phrasings
  B1  a role-as-tool spawn is repaired into hive_spawn, not blocked
  B2  coordinator may write the swarm record (Evidence/, Handoffs/, claims/)
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from _kit import load

init = load("__init__")
bus = load("bus")
tools = load("tools")
policies = load("policies")


class _FakeCtx:
    def __init__(self, config: dict | None = None):
        self.config = config or {}
        self.tools: list[dict] = []
        self.hooks: dict[str, object] = {}
        self.commands: dict[str, dict] = {}
        self.skills: dict[str, object] = {}
        self.prompt_sections: dict[str, object] = {}
        self.delegation_providers: list[object] = []
        self.injected: list[tuple[str, str]] = []

    def get_config(self, key: str, default=None):
        return self.config.get(key, default)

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
        args = args or {}
        if name in tools.TOOL_HANDLERS:
            return tools.TOOL_HANDLERS[name](args, session_id=session_id)
        return json.dumps({"ok": False, "error": f"unknown tool {name}"})


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setattr(tools, "_db_path", lambda: bus.db_path())
    with init._OPT_IN_LOCK:
        init._LIVE_LLM_SESSIONS.clear()
        init._SWARM_OPT_IN_SESSIONS.clear()
        init._SLASH_OPT_IN_SESSIONS.clear()
        init._SWARM_DISCOVERY_SESSIONS.clear()
        init._OPT_OUT_SESSIONS.clear()
        init._TURN_STATUS_ONLY_SESSIONS.clear()
    with init._ROLE_HINT_LOCK:
        init._ROLE_HINT_QUEUE.clear()
    return tmp_path


def _blocked(res) -> bool:
    return bool(res) and str(res.get("action") or "") == "block"


# ---------------------------------------------------------------- A1


def test_a1_swarm_command_registered_and_launches(env, monkeypatch):
    ctx = _FakeCtx()
    init.register(ctx)
    assert "swarm" in ctx.commands, "no bare /swarm command is registered"
    monkeypatch.setenv("HERMES_SESSION_KEY", "sess_a1")
    out = ctx.commands["swarm"]["fn"]("build the feature factory", session_key="sess_a1")
    assert "launch queued" in out.lower(), out
    assert ctx.injected and "build the feature factory" in ctx.injected[-1][1]


# ---------------------------------------------------------------- A2


def test_a2_reading_the_skill_does_not_block_tools(env):
    sid = "sess_a2"
    init.mark_swarm_discovery(sid)  # what skill_view('swarm') does today
    res = init._on_pre_tool_call(
        tool_name="write_file",
        args={"path": "C:/tmp/x.md", "content": "hello"},
        session_id=sid,
    )
    assert not _blocked(res), f"reading a skill armed a blocking swarm: {res}"


def test_a2b_user_armed_session_still_guards(env):
    sid = "sess_a2b"
    init.mark_swarm_opt_in(sid, slash_or_skill=True)
    init.mark_swarm_discovery(sid)
    res = init._on_pre_tool_call(
        tool_name="write_file",
        args={"path": "C:/tmp/x.md", "content": "hello"},
        session_id=sid,
    )
    assert _blocked(res), "an explicitly armed session must still guard solo edits"


def test_a2c_swarm_off_disarms(env):
    sid = "sess_a2c"
    init.mark_swarm_opt_in(sid, slash_or_skill=True)
    init.mark_swarm_discovery(sid)
    assert init._is_user_armed(sid)
    ctx = _FakeCtx()
    init.register(ctx)
    out = ctx.commands["swarm"]["fn"]("off", session_key=sid, session_id=sid)
    assert "disarm" in out.lower() or "off" in out.lower()
    assert not init._is_user_armed(sid)
    assert not init._is_discovery_locked(sid)


# ---------------------------------------------------------------- A3


@pytest.mark.parametrize(
    "text",
    [
        "/swarm build the feature",
        "/swarm Feature Factory v5 (swarm edition)",
        "/swarm ship the settings page",
        "The user has invoked the 'swarm' skill\nBuild the studio app",
        '[IMPORTANT: The user has invoked the "swarm" skill]\nShip it',
    ],
)
def test_a3_opt_in_phrases_accepted(text):
    assert init._is_opt_in_text_segment(text), text


@pytest.mark.parametrize(
    "text",
    [
        "don't use a swarm for this",
        "no swarm please",
        "explain how the swarm plugin works",
        "Feature Factory v5 (swarm edition)",
        "run it as a swarm please",
        "use a swarm for this goal",
        "start a swarm",
        "swarm this whole thing",
        "let's do this with the hermes swarm",
        "Start a persistent-teammate swarm for this goal: off",
        "[swarm] Start an autonomous swarm for this goal",
        "/swarm off",
        "/swarm status",
        "/swarm help",
    ],
)
def test_a3_opt_out_phrases_rejected(text):
    assert not init._is_opt_in_text_segment(text), text


# ---------------------------------------------------------------- B1


def test_b1_role_as_tool_spawn_is_repaired_not_blocked(env):
    sid = "sess_b1"
    init.mark_swarm_opt_in(sid, slash_or_skill=True)
    res = init._on_pre_tool_call(
        tool_name="tool_call",
        args={"calls": [{"name": "coordinator", "role": "coordinator", "brief": "go"}]},
        session_id=sid,
        tool_call_id="tc_b1",
    )
    assert not _blocked(res), f"single-teammate spawn was refused: {res}"
    if res is not None:
        calls = (res.get("args") or {}).get("calls") or []
        assert calls and calls[0]["name"] == "hive_spawn", res


# ---------------------------------------------------------------- B2


def test_b2_coordinator_can_write_the_record():
    eff = policies.resolve_effective_write_policy("coordinator")
    globs = " ".join(eff.write_paths).lower()
    assert eff.can_write
    assert ".swarm/**" in globs, f"coordinator missing default record glob in {eff.write_paths}"


# ---------------------------------------------------------------- B3 / C4 / G2


def test_b3_lane_may_write_the_record():
    eff = policies.resolve_effective_write_policy("coder", allowed_paths=["src/**"])
    globs = " ".join(eff.write_paths).lower()
    assert "src/**" in globs
    assert ".swarm/**" in globs, eff.write_paths


def test_b3_record_globs_are_config_overridable():
    try:
        policies.set_record_globs("Evidence/**, Claims/**")
        eff = policies.resolve_effective_write_policy("coder", allowed_paths=["src/**"])
        globs = " ".join(eff.write_paths).lower()
        assert "evidence/**" in globs and "claims/**" in globs, eff.write_paths
    finally:
        policies.set_record_globs("")
    assert ".swarm/**" in " ".join(policies.resolve_effective_write_policy("coder", allowed_paths=["src/**"]).write_paths).lower()


def test_c4_parked_lane_is_not_forced_to_submit(env):
    sid = "sess_c4"
    init.mark_swarm_opt_in(sid, slash_or_skill=True)
    base = {"session_id": sid, "changed_paths": ["a.py"], "coding": True}
    # a parked/blocked report is not a completion
    assert init._on_pre_verify(**base, final_response="Blocked — waiting on a decision from @coordinator", attempt=0) is None
    # never nudge the same turn twice
    assert init._on_pre_verify(**base, final_response="Done, all checks pass", attempt=1) is None


def test_g2_owner_outranks_stale_strings():
    prompt = init._ROOT_PROMPT_PREFIX
    assert "user's newest instruction" in prompt
    assert "Runtime Hooks >" not in prompt, "a stale string must not outrank the owner"


# ---------------------------------------------------------------- E4 / G1


def test_e4_armed_primary_may_measure_read_only(env):
    sid = "sess_e4"
    init.mark_swarm_opt_in(sid, slash_or_skill=True)
    # hashing / counting inside a script is measurement, not building
    assert not _blocked(
        init._on_pre_tool_call(
            tool_name="execute_code",
            args={"code": "import hashlib,pathlib\np=pathlib.Path('a.md')\nprint(hashlib.sha256(p.read_bytes()).hexdigest(), len(p.read_text().splitlines()))"},
            session_id=sid,
        )
    )
    # plain inspection commands are allowed
    assert not _blocked(
        init._on_pre_tool_call(tool_name="terminal", args={"command": "sha256sum docs/x.md"}, session_id=sid)
    )
    assert not _blocked(
        init._on_pre_tool_call(tool_name="terminal", args={"command": "git diff --stat | tail -5"}, session_id=sid)
    )


def test_e4_armed_primary_still_cannot_build(env):
    sid = "sess_e4b"
    init.mark_swarm_opt_in(sid, slash_or_skill=True)
    assert _blocked(
        init._on_pre_tool_call(
            tool_name="execute_code",
            args={"code": "open('server.py','w').write('x=1')\n"},
            session_id=sid,
        )
    )
    assert _blocked(
        init._on_pre_tool_call(tool_name="terminal", args={"command": "pytest -q"}, session_id=sid)
    )
