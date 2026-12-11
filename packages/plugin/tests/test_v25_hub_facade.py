"""v25.2b split suite: ``event_hub.py`` as a thin facade over cohesive ``_hub/*`` submodules.

Proves (1) import + symbol parity for package-relative and bare imports,
(2) ``monkeypatch.setattr`` propagation from the facade to the owning
submodule (so the Desktop bridge / stream store / sidecar see patched
callables), (3) ``live_state.json`` sidecar round-trip/throttle/fencing, and
(4) ``LIVE_MEMBER_STREAM`` active liveness, text caps, settle and iteration
resets behave exactly as the pre-split single module did.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import threading
import time
from pathlib import Path

import pytest
from _kit import load

event_hub = load("event_hub")

PLUGIN_DIR = Path(event_hub.__file__).resolve().parent
HUB_DIR = PLUGIN_DIR / "_hub"
HUB_SUBMODULES = ("sidecar", "core", "telemetry", "live_stream")

REQUIRED_SYMBOLS = (
    # singletons + classes
    "EVENT_HUB",
    "LIVE_MEMBER_STREAM",
    "EventHub",
    "LiveMemberStreamStore",
    "_BOX",
    "_SHARED_MOD_KEY",
    # coalescing constants (consumed by tests and dashboard transports)
    "_EVENT_SEG_RE",
    "_COALESCE_EVENTS",
    "_ACTIVITY_COALESCE_EVENTS",
    "_SLOW_COALESCE_EVENTS",
    "_STREAM_OR_TOOL_EVENTS",
    "_CRITICAL_EVENT_PREFIXES",
    "_LOW_PRIO_EVENTS",
    "_COALESCE_INTERVAL_S",
    "_ACTIVITY_COALESCE_INTERVAL_S",
    "_SLOW_COALESCE_INTERVAL_S",
    "_BRIDGE_QUEUE_MAX",
    "_MAX_STREAM_SESSIONS",
    "_MAX_TEXT_CHARS",
    "_TRIMMED_TEXT_CHARS",
    "_ACTIVE_TEXT_TRIM_THRESHOLD",
    "_MAX_RECENT_TOOLS",
    "_MAX_COALESCED_CHUNK",
    "_SETTLED_TTL_S",
    # sidecar contract
    "_SIDECAR_FILENAME",
    "_SIDECAR_MIN_INTERVAL_S",
    "_SIDECAR_MAX_AGE_S",
    "_SIDECAR_PREVIEW_CHARS",
    "_SIDECAR_LOCK",
    "_SIDECAR_LAST_WRITE",
    "_SIDECAR_DEFAULT_DIR",
    "_SIDECAR_BOUND_DIRS",
    "_canonical_dir_key",
    "bind_live_state_dir",
    "write_live_state_sidecar",
    "read_live_state_sidecar",
    "_collect_inproc_activity_and_telemetry",
    "mirror_live_telemetry_sidecar",
    # hub internals + stream API
    "_safe_event_type",
    "_tail_cap",
    "_bridge_priority",
    "_bridge_coalesce_key",
    "_enqueue_coalesced",
    "_resolve_lineage_owner",
    "_broadcast_desktop",
    "_shared_state",
    "stream_set_thinking",
    "stream_set_text",
    "stream_tool_start",
    "stream_tool_end",
    "stream_settle",
    "stream_clear",
    "stream_snapshot",
    "stream_has_active_turn",
    "stream_active_turn_meta",
    "stream_rekey_tool",
    "stream_begin_iteration",
)


def _hub_mod(name: str):
    """Submodule of the ``_hub`` package this facade was imported through."""
    return sys.modules[f"{event_hub.__package__}._hub.{name}"]


def _live_mod(obj):
    """Module that actually owns an object's class (the copy that built the singleton)."""
    return sys.modules[type(obj).__module__]


def _line_count(path: Path) -> int:
    return len(path.read_text(encoding="utf-8").splitlines())


def test_v25_hub_facade_layout_and_symbol_parity() -> None:
    # 1. Size contract: thin facade, every concern file bounded.
    assert _line_count(PLUGIN_DIR / "event_hub.py") <= 150
    for name in HUB_SUBMODULES:
        path = HUB_DIR / f"{name}.py"
        assert path.is_file(), f"missing _hub/{name}.py"
        assert _line_count(path) <= 1100, f"_hub/{name}.py exceeds 1100 lines"

    # 2. Every historical symbol still resolves, by attribute and by dir().
    visible = set(dir(event_hub))
    missing = [sym for sym in REQUIRED_SYMBOLS if not hasattr(event_hub, sym)]
    assert missing == [], f"facade lost symbols: {missing}"
    assert not [sym for sym in REQUIRED_SYMBOLS if sym not in visible]

    # 3. Symbols are owned by the cohesive concern files, not re-implemented.
    sidecar = _hub_mod("sidecar")
    core = _hub_mod("core")
    telemetry = _hub_mod("telemetry")
    live_stream = _hub_mod("live_stream")
    assert event_hub.write_live_state_sidecar is sidecar.write_live_state_sidecar
    assert event_hub.read_live_state_sidecar is sidecar.read_live_state_sidecar
    assert event_hub.bind_live_state_dir is live_stream.bind_live_state_dir
    assert event_hub.EventHub is core.EventHub
    assert event_hub.LiveMemberStreamStore is live_stream.LiveMemberStreamStore
    assert event_hub._collect_inproc_activity_and_telemetry is telemetry._collect_inproc_activity_and_telemetry
    assert event_hub.stream_clear is live_stream.stream_clear
    assert event_hub._BOX is live_stream._BOX

    # 4. One process-wide hub/store pair, still wired store <- hub.
    assert event_hub.EVENT_HUB is live_stream.EVENT_HUB
    assert event_hub.LIVE_MEMBER_STREAM is live_stream.LIVE_MEMBER_STREAM
    assert type(event_hub.EVENT_HUB).__module__.endswith("_hub.core")
    assert type(event_hub.LIVE_MEMBER_STREAM).__module__.endswith("_hub.live_stream")
    assert event_hub.EVENT_HUB._stream_store is event_hub.LIVE_MEMBER_STREAM

    # 5. Constant values are unchanged from the single-module layout.
    assert event_hub._SHARED_MOD_KEY == "_hermes_swarm_shared_event_hub_v8"
    assert event_hub._COALESCE_INTERVAL_S == 0.10
    assert event_hub._ACTIVITY_COALESCE_INTERVAL_S == 0.12
    assert event_hub._SLOW_COALESCE_INTERVAL_S == 0.40
    assert event_hub._MAX_STREAM_SESSIONS == 256
    assert event_hub._MAX_TEXT_CHARS == 65536
    assert event_hub._MAX_COALESCED_CHUNK == 16384
    assert event_hub._SIDECAR_FILENAME == "live_state.json"
    assert event_hub._SIDECAR_MIN_INTERVAL_S == 0.50
    assert event_hub._SIDECAR_MAX_AGE_S == 15.0

    # 6. Incidental stdlib imports of the single-module layout still resolve by forwarding.
    import asyncio as _asyncio
    import os as _os

    assert event_hub.os is _os
    assert event_hub.asyncio is _asyncio
    assert event_hub.Path is Path
    assert event_hub._tail_cap("abcdef", 3) == "def"


def test_v25_hub_facade_bare_import_parity(monkeypatch: pytest.MonkeyPatch) -> None:
    # Load packages/plugin/event_hub.py the way _load_sibling_module does: by path,
    # with an empty __package__, forcing the bare-import branch of the facade.
    name = "hermes_swarm_event_hub_bare_probe"
    spec = importlib.util.spec_from_file_location(name, PLUGIN_DIR / "event_hub.py")
    assert spec is not None and spec.loader is not None
    bare = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, bare)
    spec.loader.exec_module(bare)

    assert bare.__package__ == ""
    assert callable(bare.EVENT_HUB.publish)
    assert callable(bare.stream_set_text)
    assert bare._SIDECAR_FILENAME == "live_state.json"
    # The shared box keeps a single hub/store across both import flavours.
    assert bare.EVENT_HUB is event_hub.EVENT_HUB
    assert bare.LIVE_MEMBER_STREAM is event_hub.LIVE_MEMBER_STREAM
    # Monkeypatching the bare facade reaches its own top-level "_hub" package only.
    patched = lambda evt, payload: None  # noqa: E731
    bare._broadcast_desktop = patched
    assert bare._broadcast_desktop is patched
    assert sys.modules["_hub.core"]._broadcast_desktop is patched
    assert event_hub._broadcast_desktop is not patched  # package-relative copy untouched


def test_v25_hub_facade_monkeypatch_propagation(monkeypatch: pytest.MonkeyPatch) -> None:
    core = _hub_mod("core")
    live_stream = _hub_mod("live_stream")
    sidecar = _hub_mod("sidecar")
    live_core = _live_mod(event_hub.EVENT_HUB)

    # 1. Bridge callable patched on the facade reaches the facade's own submodule copy.
    delivered: list[tuple[str, dict]] = []
    got_one = threading.Event()

    def _fake_broadcast(event_type: str, payload: dict) -> None:
        delivered.append((event_type, dict(payload)))
        got_one.set()

    assert core._broadcast_desktop is event_hub._broadcast_desktop
    monkeypatch.setattr(event_hub, "_broadcast_desktop", _fake_broadcast)
    assert core._broadcast_desktop is _fake_broadcast
    assert event_hub._broadcast_desktop is _fake_broadcast

    # The bridge worker resolves ``_broadcast_desktop`` in the module that built the
    # singleton; patch that copy too (same pattern as the v81 realtime suite).
    monkeypatch.setattr(live_core, "_broadcast_desktop", _fake_broadcast)
    event_hub.EVENT_HUB.publish("board.post", root_swarm_id="sw-v25-hub", payload={"seq": 1})
    assert got_one.wait(timeout=3.0), "bridge worker did not dispatch through the patched callable"
    assert delivered and delivered[0][0] == "board.post"
    assert delivered[0][1]["root_swarm_id"] == "sw-v25-hub"
    monkeypatch.undo()

    # 2. Undo propagates back into the owning submodule, and stays a single binding.
    assert core._broadcast_desktop is event_hub._broadcast_desktop
    assert core._broadcast_desktop is not _fake_broadcast

    # 3. Facade-level function patch reaches the module that actually calls it.
    orig_settle = live_stream.stream_settle

    def _spy_settle(session_id: str, **kwargs):
        return orig_settle(session_id, **kwargs)

    monkeypatch.setattr(event_hub, "stream_settle", _spy_settle)
    assert live_stream.stream_settle is _spy_settle
    monkeypatch.undo()
    assert live_stream.stream_settle is orig_settle

    # 4. Sidecar scalars are live descriptors over the sidecar module, not stale copies.
    assert event_hub._SIDECAR_BOUND_DIRS is sidecar._SIDECAR_BOUND_DIRS
    assert event_hub._SIDECAR_LAST_WRITE is sidecar._SIDECAR_LAST_WRITE
    monkeypatch.setattr(event_hub, "_SIDECAR_DEFAULT_DIR", "/tmp/v25-probe")
    assert sidecar._SIDECAR_DEFAULT_DIR == "/tmp/v25-probe"
    monkeypatch.undo()
    assert event_hub._SIDECAR_DEFAULT_DIR == sidecar._SIDECAR_DEFAULT_DIR


def test_v25_hub_facade_sidecar_roundtrip_throttle_and_idle_cleanup(tmp_path: Path) -> None:
    sc_dir = tmp_path / "v25_sidecar"
    sc_dir.mkdir(parents=True, exist_ok=True)
    sidecar_file = sc_dir / "live_state.json"

    # 1. Atomic write + 500ms throttle + forced write.
    wrote1 = event_hub.write_live_state_sidecar(
        sc_dir,
        {"active_turns": {"s1": {"phase": "thinking"}}, "activity": {"s1": {"phase": "thinking"}}},
        min_interval_s=0.5,
    )
    assert wrote1 is True and sidecar_file.exists()
    wrote2 = event_hub.write_live_state_sidecar(
        sc_dir,
        {"active_turns": {"s1": {"phase": "streaming"}}},
        min_interval_s=0.5,
    )
    assert wrote2 is False
    assert event_hub.write_live_state_sidecar(sc_dir, {"active_turns": {"s1": {}}}, force=True) is True

    parsed = json.loads(sidecar_file.read_text(encoding="utf-8"))
    assert parsed["pid"] > 0 and "updated_ts" in parsed

    # 2. Fresh read succeeds, stale read is fenced off, idle payload deletes the file.
    assert event_hub.read_live_state_sidecar(sc_dir) is not None
    stale = {
        "pid": 99999,
        "updated_ts": time.time() - 60.0,
        "active_turns": {"s1": {"phase": "thinking"}},
    }
    sidecar_file.write_text(json.dumps(stale), encoding="utf-8")
    assert event_hub.read_live_state_sidecar(sc_dir, max_age_s=15.0) is None
    assert event_hub.write_live_state_sidecar(sc_dir, None) is True
    assert not sidecar_file.exists()

    # 3. bind_live_state_dir + LIVE_MEMBER_STREAM.mirror_sidecar share the same contract.
    hub = event_hub.LIVE_MEMBER_STREAM
    hub.clear()
    event_hub.bind_live_state_dir(sc_dir, root_swarm_id="sw-v25-sc")
    try:
        hub.set_text("s_v25_live", "Drafting patch...", root_swarm_id="sw-v25-sc", scope_id="sw-v25-sc")
        assert sidecar_file.exists()
        mirror = event_hub.read_live_state_sidecar(sc_dir)
        assert mirror is not None
        assert "s_v25_live" in (mirror.get("active_turns") or {})
        assert "s_v25_live" in (mirror.get("streams") or {})

        hub.settle_session("s_v25_live")
        assert not sidecar_file.exists(), "live_state.json must be removed once active turns drop to 0"
    finally:
        event_hub.bind_live_state_dir(None, root_swarm_id="sw-v25-sc")
        hub.clear()


def test_v25_hub_facade_stream_liveness_text_caps_and_settle() -> None:
    hub = event_hub.LIVE_MEMBER_STREAM
    hub.clear()
    sid = "s_v25_hub_caps"
    root = "sw-v25-caps"
    try:
        # 1. Thinking accumulates and the active turn is live.
        snap = event_hub.stream_set_thinking(sid, "phase one ", root_swarm_id=root, scope_id=root)
        assert snap is not None and snap["thinking_text"] == "phase one "
        assert snap["phase"] == "thinking"
        assert event_hub.stream_has_active_turn(sid) is True
        assert hub.active_turn_count() >= 1
        meta = event_hub.stream_active_turn_meta(sid)
        assert meta is not None and meta["root_swarm_id"] == root

        # 2. Text buffers are tail-capped at _MAX_TEXT_CHARS.
        limit = event_hub._MAX_TEXT_CHARS
        huge = "y" * (limit + 4096)
        snap = event_hub.stream_set_text(sid, huge, root_swarm_id=root, scope_id=root)
        assert snap is not None
        assert len(snap["assistant_draft"]) == limit
        assert snap["assistant_draft"].endswith("y")

        # 3. Settling drops liveness, keeps the bounded snapshot, and never reopens.
        gen_before = int(snap["stream_gen"])
        assert gen_before >= 1
        settled = event_hub.stream_settle(sid, root_swarm_id=root, scope_id=root)
        assert settled is not None and settled["phase"] == "settled"
        assert event_hub.stream_has_active_turn(sid) is False
        assert hub.active_turn_count() == 0
        assert hub.tool_end(sid, "late-tool") is None
        assert int(event_hub.stream_snapshot(sid)["stream_gen"]) >= gen_before

        # 4. begin_iteration resets per-round draft/thinking and bumps the iteration counter.
        second = "s_v25_hub_iter"
        event_hub.stream_set_thinking(second, "round one", root_swarm_id=root, scope_id=root)
        event_hub.stream_set_text(second, "round one draft", root_swarm_id=root, scope_id=root)
        before = event_hub.stream_snapshot(second)
        assert before is not None and before["assistant_draft"] == "round one draft"
        event_hub.stream_begin_iteration(second)
        after = event_hub.stream_snapshot(second)
        assert after is not None
        assert after["assistant_draft"] == "" and after["thinking_text"] == ""
        assert int(after["iter_seq"]) == int(before["iter_seq"]) + 1

        # 5. Settled entries age out of snapshots (6s TTL) and clear_session drops them.
        third = "s_v25_hub_ttl"
        event_hub.stream_set_text(third, "almost done", root_swarm_id=root, scope_id=root)
        event_hub.stream_settle(third, settled_ts=time.time() - event_hub._SETTLED_TTL_S - 1.0)
        assert event_hub.stream_snapshot(third) is None
        event_hub.stream_set_text(third, "reopened", root_swarm_id=root, scope_id=root)
        assert event_hub.stream_snapshot(third) is not None
        event_hub.stream_clear(third, root_swarm_id=root, scope_id=root)
        assert event_hub.stream_snapshot(third) is None
    finally:
        for session in (sid, "s_v25_hub_iter", "s_v25_hub_ttl"):
            event_hub.stream_clear(session, root_swarm_id=root, scope_id=root)
        hub.clear()
