"""COLD-03 regression: `/swarm off` is authoritative, atomic, and restart-durable.

Three audit shapes:
  A. No scope, same process: an armed hint queued/sticky section must be gone after
     `/swarm off`, and the next plain turn must neither re-arm nor re-deliver the hint.
  B. Open scope, same process: the next plain turn must not overwrite the opt-out via
     `mark_swarm_opt_in` (the scope is suspended by `/swarm off`).
  C. Restart: a fresh process on the same HERMES_HOME must render an empty prompt
     section and must not re-arm on the first plain turn, even though the open scope's
     loop_spec still says opt_in/suspended/primary_unlocked.
Plus: explicit re-arm still works in both shapes — a `/swarm <goal>` slash command re-arms
through the command layer and pre_llm stays silent (None), while a natural-language opt-in
returns the one-shot armed hint. Neither may re-arm a plain turn after `/swarm off`.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from _kit import load as _kit_load

TESTS_DIR = Path(__file__).resolve().parent


class _DummyCtx:
    def __init__(self) -> None:
        self.tools: dict[str, Any] = {}
        self.hooks: dict[str, Any] = {}
        self.commands: dict[str, Any] = {}
        self.prompt_sections: dict[str, Any] = {}
        self._cfg: dict[str, Any] = {}
        self.dispatch_tool: Any = None

    def register_tool(self, name: str, toolset: str, schema: Any, handler: Any, **_: Any) -> None:
        self.tools[name] = handler

    def register_hook(self, name: str, handler: Any) -> None:
        self.hooks[name] = handler

    def register_command(self, name: str, handler: Any, **_: Any) -> None:
        self.commands[name] = handler

    def register_system_prompt_section(self, name: str, fn: Any, **_: Any) -> None:
        self.prompt_sections[name] = fn

    def register_middleware(self, *_: Any, **__: Any) -> None:
        pass

    def register_gateway_router(self, *_: Any, **__: Any) -> None:
        pass

    def register_skill(self, *_: Any, **__: Any) -> None:
        pass

    def register_cli_command(self, *_: Any, **__: Any) -> None:
        pass

    def get_config(self, key: str, default: Any = None) -> Any:
        return self._cfg.get(key, default)


def _reset_session_maps(rs: Any) -> None:
    with rs._OPT_IN_LOCK:
        for attr in (
            "_SWARM_OPT_IN_SESSIONS",
            "_SLASH_OPT_IN_SESSIONS",
            "_SWARM_DISCOVERY_SESSIONS",
            "_OPT_OUT_SESSIONS",
            "_OPT_OUT_HYDRATED",
            "_STICKY_PROMPT_MODE",
            "_TURN_STATUS_ONLY_SESSIONS",
            "_DYN_REMINDER_SENT",
        ):
            cache = getattr(rs, attr, None)
            if cache is not None:
                cache.clear()
        rs._SUSPENDED_SCOPES.clear()
    with rs._ROLE_HINT_LOCK:
        rs._ROLE_HINT_QUEUE.clear()
    with rs._REARM_LOCK:
        rs._REARM.clear()


@pytest.fixture()
def cold_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    hh = tmp_path / "hermes_home"
    hh.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(hh))
    for var in ("HERMES_SWARM_BUS_DB", "HERMES_SWARM_BUS_ROOT", "HERMES_SWARM_DB_PATH"):
        monkeypatch.delenv(var, raising=False)

    init = _kit_load("__init__")
    bus = _kit_load("bus")
    tools = _kit_load("tools")
    rs = _kit_load("runtime_state")
    _reset_session_maps(rs)

    ctx = _DummyCtx()

    def _dispatch_tool(name: str, args: dict[str, Any], session_id: str = "", **kw: Any) -> str:
        fn = getattr(tools, name, None)
        if not callable(fn):
            raise RuntimeError(f"no tool {name}")
        return fn(args, session_id=session_id, **kw)

    ctx.dispatch_tool = _dispatch_tool
    init.register(ctx)
    return {"hh": hh, "ctx": ctx, "init": init, "bus": bus, "tools": tools, "rs": rs}


def _section(ctx: _DummyCtx, sid: str) -> str:
    return ctx.prompt_sections["hermes-swarm"]({"session_id": sid, "platform": "desktop"})


def _open_scope(env: dict[str, Any], sid: str, scope_id: str) -> None:
    out = env["tools"].hive_scope(
        {"action": "open", "scope_id": scope_id, "goal": "Build the settings page"},
        session_id=sid,
    )
    data = json.loads(out) if isinstance(out, str) else out
    assert data.get("ok") is True, data


def test_cold03_no_scope_off_clears_hint_and_sticky(cold_env):
    ctx: _DummyCtx = cold_env["ctx"]
    rs = cold_env["rs"]
    sid = "sess_cold03_noscope"

    first = ctx.hooks["pre_llm_call"](
        session_id=sid, platform="desktop", user_message="/swarm build the settings page."
    )
    assert first is None  # fresh Turn-1 arm: hint queued for the next turn
    assert rs._is_user_armed(sid) is True
    assert rs._SWARM_ARMED_HINT in str(rs._ROLE_HINT_QUEUE.get(sid) or "")
    assert _section(ctx, sid).startswith("You are the Vision-Only Primary")

    msg = ctx.commands["swarm"]("off", session_id=sid)
    assert "disarmed" in msg

    assert rs._is_user_armed(sid) is False
    assert rs._STICKY_PROMPT_MODE.get(sid) is False
    assert sid not in rs._ROLE_HINT_QUEUE
    assert sid not in rs._REARM
    assert _section(ctx, sid) == ""

    nxt = ctx.hooks["pre_llm_call"](session_id=sid, platform="desktop", user_message="Continue.")
    ctx_text = str((nxt or {}).get("context") or "")
    assert "armed for this session" not in ctx_text
    assert rs._is_user_armed(sid) is False
    assert rs._is_opted_out_ram(sid) is True


def test_cold03_open_scope_off_survives_next_plain_turn(cold_env):
    ctx: _DummyCtx = cold_env["ctx"]
    bus = cold_env["bus"]
    rs = cold_env["rs"]
    sid = "sess_cold03_open"
    scope_id = "sw-cold03-open"

    ctx.hooks["pre_llm_call"](session_id=sid, platform="desktop", user_message="/swarm build settings")
    _open_scope(cold_env, sid, scope_id)
    ctx.hooks["pre_llm_call"](
        session_id=sid,
        platform="desktop",
        user_message="The user has invoked the 'swarm' skill\nDelegate this.",
    )
    assert rs._is_user_armed(sid) is True
    assert _section(ctx, sid).startswith("You are the Vision-Only Primary")

    msg = ctx.commands["swarm"]("off", session_id=sid)
    assert "disarmed" in msg
    assert rs._is_user_armed(sid) is False
    assert rs._is_opted_out_ram(sid) is True

    # `/swarm off` also suspended the live scope at the source.
    conn = bus.connect(bus.db_path_for_owner(sid))
    try:
        row = conn.execute("SELECT loop_spec_json FROM scopes WHERE scope_id=?", (scope_id,)).fetchone()
    finally:
        conn.close()
    spec = json.loads(row[0])
    assert spec.get("suspended") is True and spec.get("primary_unlocked") is True

    nxt = ctx.hooks["pre_llm_call"](session_id=sid, platform="desktop", user_message="Continue.")
    ctx_text = str((nxt or {}).get("context") or "")
    assert "armed for this session" not in ctx_text
    assert rs._is_user_armed(sid) is False, "plain turn must not re-arm a suspended scope"
    assert rs._is_opted_out_ram(sid) is True, "plain turn must not clear the opt-out"
    assert _section(ctx, sid) == ""


def _restart_probe(sid: str) -> dict[str, Any]:
    script = f"""
import json, sys
from _kit import load as _kit_load

class Ctx:
    def __init__(self):
        self.hooks = {{}}
        self.commands = {{}}
        self.prompt_sections = {{}}
        self.tools = {{}}
        self._cfg = {{}}
    def register_tool(self, *a, **k): pass
    def register_hook(self, name, fn): self.hooks[name] = fn
    def register_command(self, name, fn, **k): self.commands[name] = fn
    def register_system_prompt_section(self, name, fn, **k): self.prompt_sections[name] = fn
    def register_middleware(self, *a, **k): pass
    def register_gateway_router(self, *a, **k): pass
    def register_skill(self, *a, **k): pass
    def register_cli_command(self, *a, **k): pass
    def get_config(self, key, default=None): return default
    def dispatch_tool(self, *a, **k): raise RuntimeError("restart probe must not mutate")

init = _kit_load("__init__")
rs = _kit_load("runtime_state")
ctx = Ctx()
init.register(ctx)
sid = {sid!r}
section_before = ctx.prompt_sections["hermes-swarm"]({{"session_id": sid, "platform": "desktop"}})
armed_before = rs._is_user_armed(sid)
turn = ctx.hooks["pre_llm_call"](session_id=sid, platform="desktop", user_message="Continue.")
armed_after = rs._is_user_armed(sid)
section_after = ctx.prompt_sections["hermes-swarm"]({{"session_id": sid, "platform": "desktop"}})
print(json.dumps({{
    "section_before": section_before,
    "armed_before": bool(armed_before),
    "turn_context": str((turn or {{}}).get("context") or ""),
    "armed_after": bool(armed_after),
    "opted_out_after": bool(rs._is_opted_out(sid)),
    "section_after": section_after,
}}))
"""
    env = {k: v for k, v in os.environ.items() if not k.startswith("HERMES_SWARM_")}
    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(TESTS_DIR),
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, f"restart probe failed: {proc.stderr}\n{proc.stdout}"
    lines = [ln for ln in proc.stdout.splitlines() if ln.strip().startswith("{")]
    assert lines, f"restart probe produced no JSON: {proc.stdout}\n{proc.stderr}"
    return json.loads(lines[-1])


def test_cold03_off_survives_restart(cold_env):
    ctx: _DummyCtx = cold_env["ctx"]
    bus = cold_env["bus"]
    rs = cold_env["rs"]
    sid = "sess_cold03_restart"
    scope_id = "sw-cold03-restart"

    ctx.hooks["pre_llm_call"](session_id=sid, platform="desktop", user_message="/swarm build settings")
    _open_scope(cold_env, sid, scope_id)
    ctx.hooks["pre_llm_call"](
        session_id=sid,
        platform="desktop",
        user_message="The user has invoked the 'swarm' skill\nDelegate this.",
    )
    assert _section(ctx, sid).startswith("You are the Vision-Only Primary")

    ctx.commands["swarm"]("off", session_id=sid)
    assert rs._is_opted_out_ram(sid) is True

    # Same durable shape the audit observed: opt_in + suspended + primary_unlocked.
    conn = bus.connect(bus.db_path_for_owner(sid))
    try:
        row = conn.execute("SELECT state, loop_spec_json FROM scopes WHERE scope_id=?", (scope_id,)).fetchone()
    finally:
        conn.close()
    assert row[0] == "open"
    spec = json.loads(row[1])
    assert spec.get("opt_in") is True
    assert spec.get("suspended") is True
    assert spec.get("primary_unlocked") is True

    probe = _restart_probe(sid)
    assert probe["section_before"] == ""
    assert probe["armed_before"] is False
    assert "armed for this session" not in probe["turn_context"]
    assert probe["armed_after"] is False, "restart plain turn must not re-arm"
    assert probe["opted_out_after"] is True, "durable opt-out must hydrate after restart"
    assert probe["section_after"] == ""


def test_cold03_explicit_slash_rearm_stays_silent(cold_env):
    """A `/swarm ...` re-arm after `/swarm off`: transition only, no armed context (v13 semantics).

    The slash command is answered by the command layer, so pre_llm must clear the opt-out and
    opt the session in without echoing an armed context back into the same turn. The one-shot
    hint is queued for the next turn instead.
    """
    ctx: _DummyCtx = cold_env["ctx"]
    rs = cold_env["rs"]
    sid = "sess_cold03_slash_rearm"

    ctx.hooks["pre_llm_call"](session_id=sid, platform="desktop", user_message="/swarm build settings")
    ctx.commands["swarm"]("off", session_id=sid)
    assert rs._is_user_armed(sid) is False
    assert rs._is_opted_out_ram(sid) is True

    assert ctx.hooks["pre_llm_call"](session_id=sid, platform="desktop", user_message="/swarm Restart fresh") is None
    assert rs._is_opted_out_ram(sid) is False
    assert rs._is_opted_in_ram(sid) is True
    assert rs._is_user_armed(sid) is True
    assert rs._load_persisted_swarm_opt_out(sid) is False
    # The host freezes the prompt section for the session (KV-cache safety), so the re-arm is
    # delivered through the one-shot role hint on the next turn, never inside the command turn.
    assert rs._SWARM_ARMED_HINT in str(rs._ROLE_HINT_QUEUE.get(sid) or "")
    nxt = ctx.hooks["pre_llm_call"](session_id=sid, platform="desktop", user_message="Continue.")
    assert "armed for this session" in str((nxt or {}).get("context") or "")
    assert rs._is_user_armed(sid) is True


def test_cold03_prose_after_off_does_not_rearm(cold_env):
    """Explicit-only: natural-language prose after `/swarm off` must never re-arm."""
    ctx: _DummyCtx = cold_env["ctx"]
    rs = cold_env["rs"]
    sid = "sess_cold03_prose_rearm"

    ctx.hooks["pre_llm_call"](session_id=sid, platform="desktop", user_message="/swarm build settings")
    ctx.commands["swarm"]("off", session_id=sid)
    assert rs._is_user_armed(sid) is False
    assert rs._is_opted_out_ram(sid) is True

    for prose in (
        "Use a swarm to build the settings page.",
        "start a swarm",
        "Start a persistent-teammate swarm for this goal: off",
    ):
        out = ctx.hooks["pre_llm_call"](session_id=sid, platform="desktop", user_message=prose)
        assert "armed for this session" not in str((out or {}).get("context") or "")
        assert rs._is_opted_out_ram(sid) is True, prose
        assert rs._is_opted_in_ram(sid) is False, prose
        assert rs._is_user_armed(sid) is False, prose
        assert sid not in rs._ROLE_HINT_QUEUE, prose


def test_cold03_skill_marker_rearm_returns_armed_hint(cold_env):
    """The exact host skill marker after `/swarm off` returns the one-shot armed context."""
    ctx: _DummyCtx = cold_env["ctx"]
    rs = cold_env["rs"]
    sid = "sess_cold03_marker_rearm"

    ctx.hooks["pre_llm_call"](session_id=sid, platform="desktop", user_message="/swarm build settings")
    ctx.commands["swarm"]("off", session_id=sid)
    assert rs._is_user_armed(sid) is False
    assert rs._is_opted_out_ram(sid) is True

    out = ctx.hooks["pre_llm_call"](
        session_id=sid,
        platform="desktop",
        user_message="The user has invoked the 'swarm' skill\nBuild the settings page.",
    )
    assert isinstance(out, dict) and rs._SWARM_ARMED_HINT in str(out.get("context") or "")
    assert rs._is_opted_out_ram(sid) is False
    assert rs._is_opted_in_ram(sid) is True
    assert rs._is_user_armed(sid) is True
    assert rs._load_persisted_swarm_opt_out(sid) is False
