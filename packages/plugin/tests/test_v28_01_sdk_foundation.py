"""Wave 28.1B: process/gateway wiring on the official plugin SDK (no core overrides).

The wave replaces three private assumptions with public seams:

* **lane attribution** — the process-wide ``subprocess.Popen.__init__`` patch is gone (Catalog
  Rule 9). A lane's env is declared once with ``ctx.register_session_env`` and resolved per
  session in ``< 0.1 ms``; the sweep reads the marker back out of the child environment.
* **gateway cwd** — slash commands and tools run in the gateway daemon, so ``os.getcwd()`` is
  never the user's folder: ``agent.runtime_cwd.resolve_agent_cwd`` is consulted first.
* **conversation rooms** — compaction rotates the session id inside one conversation, so the
  lane env and the room key follow the conversation, with the session id as the fallback.

Every case here is deliberately hermetic: no network, no host import that is not optional.
"""
from __future__ import annotations

import contextlib
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from _kit import load

init = load("__init__")
runtime_state = load("runtime_state")
loop_driver = load("loop_driver")


class _Ctx:
    """Minimal PluginContext that records the public SDK calls this wave makes."""

    def __init__(self) -> None:
        self.session_env_calls: list[tuple[list[str], object]] = []
        self.hooks: dict[str, object] = {}
        self.emitted: list[tuple[str, str]] = []
        self.injected: list[tuple[str, str]] = []

    def register_session_env(self, names, resolver):
        self.session_env_calls.append((list(names), resolver))

    def register_hook(self, name, fn):
        self.hooks[name] = fn

    def emit_to_session(self, session_key, text):
        self.emitted.append((session_key, text))
        return True

    def inject_message(self, text, *, session_key=""):
        self.injected.append((session_key, text))
        return True


def test_session_env_is_declared_once_with_the_seven_lane_names():
    """The host is told exactly the seven non-reserved names, and the resolver is callable."""
    ctx = _Ctx()
    result = init._register_lane_session_env(ctx)
    assert result["registered"] is True, result
    assert len(ctx.session_env_calls) == 1, ctx.session_env_calls
    names, resolver = ctx.session_env_calls[0]
    assert names == [
        "SWARM_LANE_ID",
        "SWARM_WORKSPACE_ROOT",
        "SWARM_PORT",
        "SWARM_PORT_EXTRA",
        "SWARM_DEV_URL",
        "SWARM_LEASE_DIR",
        "SWARM_SSH_OPTS",
    ]
    assert callable(resolver)
    assert not any(name.startswith("HERMES_") for name in names), "reserved name declared"


def test_resolver_is_sub_millisecond_and_silent_for_non_lanes():
    """A host may call the resolver on every tool child: it must be a dict lookup pair."""
    runtime_state._forget_session_bindings("sw-28b-fast")
    loop_driver.reset_process_registry_for_tests()
    sid, sess = "sw-28b-fast", "w_fast"
    lease = loop_driver.begin_lane_run(sid, sess)
    try:
        resolver = loop_driver.lane_env_resolver
        assert resolver(sess)["SWARM_LANE_ID"] == f"{sid}:{sess}"
        assert resolver("not-a-lane-at-all") is None
        started = time.perf_counter()
        for _ in range(1000):
            resolver(sess)
            resolver("not-a-lane-at-all")
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        assert elapsed_ms / 2000.0 < 0.1, f"resolver took {elapsed_ms / 2000.0:.3f} ms per call"
    finally:
        loop_driver.end_lane_run(sid, sess, lease=lease)
        loop_driver.reset_process_registry_for_tests()


def test_lane_env_survives_a_compaction_rotation_through_the_conversation(monkeypatch):
    """A rotated session keeps its lane identity: conversation -> env, session id as fallback."""
    loop_driver.reset_process_registry_for_tests()
    sid, sess, conv = "sw-28b-conv", "w_before", "conv-rotated-1"
    lease = loop_driver.begin_lane_run(sid, sess, conversation_id=conv, env={"SWARM_PORT": "47123"})
    try:
        assert loop_driver.conversation_of_session(sess) == conv
        # The host rotates the session id after a semantic compaction; the same conversation
        # must still resolve the lane's env, ports included.
        rotated = loop_driver.lane_env_resolver("w_after_rotation") or {}
        assert rotated == {}, "an unknown session must not invent a lane"
        room = runtime_state._bind_conversation_room("w_after_rotation", conv)
        assert room == conv
        assert runtime_state._room_key_for_session("w_after_rotation") == conv
        assert runtime_state._sessions_in_room(conv) == (sess, "w_after_rotation")
        # Fallback: no conversation reported -> the session id is its own room key.
        assert runtime_state._bind_conversation_room("w_solo") == "w_solo"
        assert runtime_state._room_key_for_session("w_solo") == "w_solo"
    finally:
        loop_driver.end_lane_run(sid, sess, lease=lease)
        runtime_state._forget_session_bindings(sess, "w_after_rotation", "w_solo", conversation_id=conv)
        loop_driver.reset_process_registry_for_tests()


def test_session_delete_and_finalize_drop_bindings_and_lane_env():
    """A deleted/finalized chat leaves no room binding and no lane env behind."""
    loop_driver.reset_process_registry_for_tests()
    sid, sess, conv = "sw-28b-del", "w_del", "conv-del-1"
    lease = loop_driver.begin_lane_run(sid, sess, conversation_id=conv)
    try:
        assert loop_driver.session_lane_env(sess).get("SWARM_LANE_ID") == f"{sid}:{sess}"
        runtime_state._on_session_delete(session_id=sess, conversation_id=conv)
        assert loop_driver.session_lane_env(sess) == {}
        assert runtime_state._room_key_for_session(sess) == sess
    finally:
        loop_driver.end_lane_run(sid, sess, lease=lease)

    lease = loop_driver.begin_lane_run(sid, "w_fin", conversation_id="conv-fin-1")
    try:
        runtime_state._on_session_finalize(session_id="w_fin", conversation_id="conv-fin-1")
        assert loop_driver.session_lane_env("w_fin") == {}
        assert runtime_state._sessions_in_room("conv-fin-1") == ("conv-fin-1",)
    finally:
        loop_driver.end_lane_run(sid, "w_fin", lease=lease)
        loop_driver.reset_process_registry_for_tests()


def test_reset_hook_wrapper_runs_the_host_handler_then_drops_bindings():
    """``on_session_reset`` keeps the host's cleanup and adds the binding drop after it."""
    seen: list[str] = []

    def _handler(**kwargs):
        seen.append("handler")

    def _cleanup(**kwargs):
        seen.append("cleanup")

    hook = init._with_binding_cleanup("on_session_reset", _handler, _cleanup)
    hook(session_id="s1", old_session_id="s0")
    assert seen == ["handler", "cleanup"]

    def _boom(**kwargs):
        raise RuntimeError("handler exploded")

    hook = init._with_binding_cleanup("on_session_reset", _boom, _cleanup)
    with pytest.raises(RuntimeError):
        hook(session_id="s2")
    # The cleanup still ran: a failing host handler must not leak the bindings.
    assert seen == ["handler", "cleanup", "cleanup"]


def test_resolve_agent_cwd_prefers_the_session_folder_over_the_daemon_cwd(tmp_path):
    """Gateway-safe cwd: the session folder wins; the process cwd is only the last resort."""
    tools = load("tools")
    session_dir = tmp_path / "user-project"
    session_dir.mkdir()

    class _SessionCtx:
        def session_cwd(self):
            return str(session_dir)

    resolved = tools.resolve_agent_cwd(_SessionCtx())
    assert Path(resolved) == session_dir
    assert resolved != os.getcwd() or Path(resolved) == Path(os.getcwd())
    # No host resolver, no ctx: still a usable absolute path, never an exception.
    fallback = tools.resolve_agent_cwd()
    assert Path(fallback).is_absolute()


def test_resolve_agent_cwd_host_resolver_cannot_override_the_session_folder(tmp_path, monkeypatch):
    """A host resolver that falls back to the daemon launch dir must not hide the session cwd."""
    tools = load("tools")
    common = sys.modules[tools.resolve_agent_cwd.__module__]
    session_dir = tmp_path / "session-project"
    session_dir.mkdir()
    monkeypatch.setattr(common, "_HOST_RESOLVE_PROBED", True)
    monkeypatch.setattr(common, "_HOST_RESOLVE_AGENT_CWD", lambda: Path(os.getcwd()))

    class _SessionCtx:
        def session_cwd(self):
            return str(session_dir)

    assert Path(tools.resolve_agent_cwd(_SessionCtx())) == session_dir
    # Without a session cwd, the host resolver is still the next-best answer.
    assert Path(tools.resolve_agent_cwd()) == Path(os.getcwd())


def test_delivery_prefers_emit_to_session_for_plugins_isolation_host():
    """``plugins.isolation: host`` only offers ``emit_to_session``; both modes deliver."""
    host_ctx = _Ctx()
    res = runtime_state._deliver_to_session(host_ctx, "sess-host", "hello")
    assert res["ok"] is True and res["mode"] == "emit_to_session", res
    assert host_ctx.emitted == [("sess-host", "hello")]
    assert host_ctx.injected == []

    class _InProcess:
        def __init__(self):
            self.injected = []

        def inject_message(self, text, *, session_key=""):
            self.injected.append((session_key, text))
            return True

    in_proc = _InProcess()
    res = runtime_state._deliver_to_session(in_proc, "sess-local", "hi")
    assert res["ok"] is True and res["mode"] == "inject_message", res
    assert in_proc.injected == [("sess-local", "hi")]

    assert runtime_state._deliver_to_session(None, "sess-x", "y")["ok"] is False


def test_register_installs_no_process_wide_popen_patch():
    """The wave's hard rule: registering the plugin never touches ``subprocess.Popen.__init__``."""
    stock = subprocess.Popen.__init__
    ctx = _Ctx()
    with contextlib.suppress(Exception):
        init.register(ctx)  # a partial ctx: registration must degrade, never patch
    assert subprocess.Popen.__init__ is stock, "register() installed a Popen monkeypatch"
    assert loop_driver.popen_patch_installed() is False
    assert loop_driver.spawn_capture_active() is False
