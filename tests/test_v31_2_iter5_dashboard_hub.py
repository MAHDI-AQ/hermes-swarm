"""Iteration 5B Lane 5B-E tests: CI5-04, END5-02, CI5-10, RT5-08, RT5-10."""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def _mods():
    import board_state
    import bus
    from _hub import core as hub_core
    from _hub import live_stream
    from dashboard import auth, plugin_api, routes_read, routes_write, ws_transport

    return {
        "bus": bus,
        "board_state": board_state,
        "hub_core": hub_core,
        "live_stream": live_stream,
        "auth": auth,
        "plugin_api": plugin_api,
        "routes_read": routes_read,
        "routes_write": routes_write,
        "ws_transport": ws_transport,
    }


# ── CI5-04: bridge_overflow 512 cap + epoch-scoped global resync ─────────────


def test_ci5_04_bridge_overflow_cap_and_global_resync_epoch():
    m = _mods()
    hub = m["hub_core"].EventHub()

    # Cap _resync_pending_by_room at 512 even when overflowing across 560 distinct rooms.
    with hub._lock:
        for i in range(m["hub_core"]._BRIDGE_QUEUE_HARD_CAP + 560):
            room = f"sw-ov-{i % 560}"
            hub._enqueue_bridge_locked("scope.updated", f"s-{i}", room, {"type": "scope.updated", "root_swarm_id": room}, gen=1, now_mono=float(i))
        assert len(hub._resync_pending_by_room) <= 512

    # Global resync marker (root_swarm_id="") must be delivered once to EVERY room,
    # never consumed by Swarm A and lost for Swarm B.
    async def _run():
        hub2 = m["hub_core"].EventHub()
        loop = asyncio.get_running_loop()
        _, qa = hub2.subscribe(root_swarm_id="sw-ga", loop=loop, queue_maxsize=16)
        _, qb = hub2.subscribe(root_swarm_id="sw-gb", loop=loop, queue_maxsize=16)
        hub2.mark_resync_needed(reason="global_gap", dropped_type="scope.closed", root_swarm_id="")

        hub2.publish("board.post", root_swarm_id="sw-ga", scope_id="sw-ga")
        ea1 = await asyncio.wait_for(qa.get(), timeout=1.0)
        assert ea1.get("resync") is True

        # Second publish to Swarm A in the same epoch must NOT re-fire resync
        hub2.publish("board.post", root_swarm_id="sw-ga", scope_id="sw-ga")
        ea2 = await asyncio.wait_for(qa.get(), timeout=1.0)
        assert not ea2.get("resync")

        # Swarm B must STILL receive the global resync marker
        hub2.publish("board.post", root_swarm_id="sw-gb", scope_id="sw-gb")
        eb1 = await asyncio.wait_for(qb.get(), timeout=1.0)
        assert eb1.get("resync") is True

    asyncio.run(_run())


# ── END5-02: LIVE_MEMBER_STREAM.clear_scope / clear_root eager eviction ──────


def test_end5_02_clear_scope_and_clear_root_evict_immediately(tmp_path: Path):
    m = _mods()
    store = m["live_stream"].LiveMemberStreamStore()
    now = time.time()
    store.bind_bus_dir(str(tmp_path / "b1"), root_swarm_id="sw-r1")
    store.bind_bus_dir(str(tmp_path / "b2"), root_swarm_id="sw-r2")
    with store._lock:
        store._entries["s1"] = {"session_id": "s1", "scope_id": "sc-1", "root_swarm_id": "sw-r1", "phase": "streaming", "updated_ts": now}
        store._active_turns["s1"] = {"session_id": "s1", "scope_id": "sc-1", "root_swarm_id": "sw-r1", "updated_ts": now}
        store._entries["s2"] = {"session_id": "s2", "scope_id": "sc-2", "root_swarm_id": "sw-r1", "phase": "streaming", "updated_ts": now}
        store._active_turns["s2"] = {"session_id": "s2", "scope_id": "sc-2", "root_swarm_id": "sw-r1", "updated_ts": now}
        store._entries["s3"] = {"session_id": "s3", "scope_id": "sc-3", "root_swarm_id": "sw-r2", "phase": "streaming", "updated_ts": now}
        store._active_turns["s3"] = {"session_id": "s3", "scope_id": "sc-3", "root_swarm_id": "sw-r2", "updated_ts": now}

    assert store.clear_scope("sc-1") == 1
    assert "s1" not in store._active_turns and "s1" not in store._entries
    assert "s2" in store._active_turns and "s3" in store._active_turns

    assert store.clear_root("sw-r1") == 1
    assert "s2" not in store._active_turns and "sw-r1" not in store._root_bus_dirs
    assert "s3" in store._active_turns and "sw-r2" in store._root_bus_dirs


# ── RT5-08: POST Origin / Sec-Fetch-Site CSRF enforcement ────────────────────


def test_rt5_08_post_origin_csrf_protection():
    m = _mods()
    # Cross-site browser Origin MUST be refused with 403
    evil_req = SimpleNamespace(headers={"origin": "https://evil.example"}, state=SimpleNamespace())
    res_evil = m["routes_write"].say({"viewer": "sess_a"}, request=evil_req)
    assert res_evil["ok"] is False and res_evil["error_code"] == "forbidden" and res_evil["http_status"] == 403

    # Sec-Fetch-Site: cross-site MUST be refused with 403
    sfs_req = SimpleNamespace(headers={"sec-fetch-site": "cross-site"}, state=SimpleNamespace())
    res_sfs = m["routes_write"].campaign_control({"viewer": "sess_a"}, request=sfs_req)
    assert res_sfs["ok"] is False and res_sfs["error_code"] == "forbidden"

    # Loopback Origin & no-Origin native IPC/CLI MUST pass origin check
    ok_loop = SimpleNamespace(headers={"origin": "http://127.0.0.1:8787"}, state=SimpleNamespace())
    assert m["auth"]._enforce_post_origin(ok_loop) is None
    ok_ipc = SimpleNamespace(headers={}, state=SimpleNamespace())
    assert m["auth"]._enforce_post_origin(ok_ipc) is None
    assert m["auth"]._enforce_post_origin(None) is None

    # ws_transport delegates cleanly to auth._origin_allowed
    assert m["ws_transport"]._ws_origin_allowed(evil_req, host_authenticated=False) is False
    assert m["ws_transport"]._ws_origin_allowed(ok_loop, host_authenticated=False) is True


# ── RT5-10: inline-edit never uses caller payload["scope_id"] fallback ───────


def test_rt5_10_inline_edit_ignores_caller_scope_id_fallback(tmp_path: Path):
    m = _mods()
    bound_a = tmp_path / "bound_a"
    bound_b = tmp_path / "bound_b"
    bound_a.mkdir()
    bound_b.mkdir()
    (bound_a / "a.txt").write_text("room a", encoding="utf-8")
    (bound_b / "b.txt").write_text("room b", encoding="utf-8")

    db_path = tmp_path / "swarm_bus.db"
    conn = m["bus"].connect(db_path)
    try:
        m["bus"].scope_open(conn, root_swarm_id="sw-a", owner_session="sess_a", tier="B", vision_anchor="a", scope_id="sw-a")
        m["bus"].scope_open(conn, root_swarm_id="sw-b", owner_session="sess_b", tier="B", vision_anchor="b", scope_id="sw-b")
        conn.execute("UPDATE scopes SET loop_spec_json=? WHERE scope_id='sw-a'", (json.dumps({"project_root": str(bound_a)}),))
        conn.execute("UPDATE scopes SET loop_spec_json=? WHERE scope_id='sw-b'", (json.dumps({"project_root": str(bound_b)}),))
        conn.commit()

        # Caller in room sw-a passes scope_id='sw-b' trying to pivot to bound_b/b.txt
        res = m["routes_write"]._handle_inline_edit_payload(
            conn,
            m["bus"],
            "sw-a",
            "sw-a",
            "sess_a",
            "sess_a",
            {"scope_id": "sw-b", "path": "b.txt", "content": "hijacked"},
        )
        assert res["ok"] is False
        assert (bound_b / "b.txt").read_text(encoding="utf-8") == "room b"
    finally:
        conn.close()


# ── CI5-10: ws_transport syncs last_room & defers debounced resync ───────────


def test_ci5_10_ws_transport_syncs_last_room_and_defers_resync(monkeypatch):
    m = _mods()
    ws_t = m["ws_transport"]
    board = m["board_state"]

    class _FakeHub:
        def __init__(self):
            self.q = None

        def get_rev(self, room=""):
            return 0

        def subscribe(self, root_swarm_id=None, loop=None, queue_maxsize=512):
            self.q = asyncio.Queue()
            return "sub-1", self.q

        def unsubscribe(self, sub_id):
            pass

    fake_hub = _FakeHub()

    class _FakeWS:
        def __init__(self):
            self.headers = {"origin": "http://localhost:8787"}
            self.sent = []
            self._n = 0

        async def accept(self):
            pass

        async def close(self, code=1000):
            pass

        async def send_json(self, data):
            self.sent.append(data)

        async def receive_json(self):
            await asyncio.sleep(0.05)
            self._n += 1
            if self._n == 1:
                fake_hub.q.put_nowait({"type": "board.post", "root_swarm_id": "sw-r1", "scope_id": "sw-r1", "owner_session": "sess_r1", "resync": True})
                return {"type": "noop"}
            raise ws_t.WebSocketDisconnect()

    bundles = [
        ({"ok": False, "error": "no_room"}, None, None, set()),
        (
            {
                "ok": True,
                "rev": "1",
                "live_rev": 1,
                "slice_revs": {"board": "1"},
                "root_swarm": {"id": "sw-r1"},
            },
            None,
            None,
            set(),
        ),
    ]
    idx = {"i": 0}

    def _bundle(*args, **kwargs):
        cur = min(idx["i"], len(bundles) - 1)
        idx["i"] += 1
        return bundles[cur]

    monkeypatch.setattr(ws_t._auth, "_host_attested", lambda ws: True)
    monkeypatch.setattr(ws_t._auth, "_resolve_viewer_and_aliases", lambda *a, **kw: ("sess_r1", ("sess_r1",), "", False))
    monkeypatch.setattr(ws_t._auth, "_board_state", lambda: board)
    monkeypatch.setattr(ws_t._auth, "_event_hub", lambda b: (fake_hub, None))
    monkeypatch.setattr(ws_t._auth, "_resolve_viewer_db", lambda aliases, swarm_ref="": (None, "", False))
    monkeypatch.setattr(ws_t._auth, "WS_COALESCE_S", 0.0)
    monkeypatch.setattr(ws_t, "_ws_compute_bundle", _bundle)

    ws = _FakeWS()
    asyncio.run(ws_t.ws_events(ws, viewer="sess_r1", swarm=""))
    # First frame is ready(ok=False), then transitions cleanly to hello for sw-r1
    assert ws.sent[0]["type"] == "ready"
    assert ws.sent[1]["type"] == "hello"
    assert ws.sent[1]["state"]["root_swarm"]["id"] == "sw-r1"


def test_iter6a_active_turns_capped_at_max_active_turns():
    m = _mods()
    ls = m["live_stream"]
    store = ls.LiveMemberStreamStore()
    cap = ls.MAX_ACTIVE_TURNS
    assert cap == 2048
    total = cap + 60
    for i in range(total):
        store.set_thinking(f"crash-{i:04d}", "x", root_swarm_id="sw-burst", scope_id=f"sc-{i:04d}")
    with store._lock:
        assert len(store._active_turns) == cap
        assert "crash-0000" not in store._active_turns
        assert f"crash-{total - 1:04d}" in store._active_turns
        if "crash-0000" in store._entries:
            assert store._entries["crash-0000"]["phase"] == "settled"
