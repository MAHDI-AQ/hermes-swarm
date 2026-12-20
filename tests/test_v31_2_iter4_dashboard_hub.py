"""Iteration 4B Lane E tests: RT-01/04, CRASH-06, RACE-04/06/07/11, LEAK-02."""

from __future__ import annotations

import hashlib
import json
import sys
import time
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def _mods():
    import board_state
    import bus
    from _hub import core as hub_core
    from _hub import live_stream, sidecar
    from dashboard import plugin_api, routes_read, routes_write, ws_transport

    return {
        "bus": bus,
        "board_state": board_state,
        "hub_core": hub_core,
        "live_stream": live_stream,
        "sidecar": sidecar,
        "plugin_api": plugin_api,
        "routes_read": routes_read,
        "routes_write": routes_write,
        "ws_transport": ws_transport,
    }


def _seed_bound_room(bus, db_path: Path, project_root: Path, *, scope_id: str, owner: str) -> None:
    conn = bus.connect(db_path)
    try:
        bus.scope_open(conn, root_swarm_id=scope_id, owner_session=owner, tier="B", vision_anchor="g", scope_id=scope_id)
        conn.execute(
            "UPDATE scopes SET loop_spec_json=? WHERE scope_id=?",
            (json.dumps({"project_root": str(project_root)}), scope_id),
        )
        conn.commit()
    finally:
        conn.close()


# ── RT-01 / RT-04: Reject foreign caller project_root overrides ──────────────


def test_rt01_inline_edit_rejects_foreign_project_root(tmp_path: Path):
    m = _mods()
    bound = tmp_path / "bound"
    foreign = tmp_path / "foreign"
    bound.mkdir()
    foreign.mkdir()
    target_file = foreign / "secret.txt"
    target_file.write_text("do not overwrite", encoding="utf-8")

    db_path = tmp_path / "swarm_bus.db"
    _seed_bound_room(m["bus"], db_path, bound, scope_id="sw-rt01", owner="sess_rt01")

    conn = m["bus"].connect(db_path)
    try:
        res = m["routes_write"]._handle_inline_edit_payload(
            conn,
            m["bus"],
            "sw-rt01",
            "sw-rt01",
            "sess_rt01",
            "sess_rt01",
            {"project_root": str(foreign), "path": "secret.txt", "content": "pwned", "create": True},
        )
        assert res["ok"] is False
        assert res["error_code"] == "forbidden"
        assert target_file.read_text(encoding="utf-8") == "do not overwrite"
    finally:
        conn.close()


def test_rt04_say_outbox_rejects_foreign_project_root(tmp_path: Path, monkeypatch):
    m = _mods()
    bound = tmp_path / "bound"
    foreign = tmp_path / "foreign"
    bound.mkdir()
    foreign.mkdir()
    db_path = tmp_path / "swarm_bus.db"
    _seed_bound_room(m["bus"], db_path, bound, scope_id="sw-rt04", owner="sess_rt04")

    monkeypatch.setattr(m["routes_write"]._auth, "_resolve_mutation_viewer_or_error", lambda *a, **kw: ("sess_rt04", ("sess_rt04",), None))
    monkeypatch.setattr(m["routes_write"]._auth, "_resolve_viewer_db", lambda *a, **kw: (db_path, "sess_rt04", False))
    monkeypatch.setattr(m["routes_write"]._auth, "_rate_limited", lambda *a, **kw: None)
    monkeypatch.setattr(m["routes_write"]._auth, "_bus_module", lambda: m["bus"])
    monkeypatch.setattr(m["routes_write"]._auth, "_board_state", lambda: m["board_state"])

    res = m["routes_write"]._write_say(
        {"viewer": "sess_rt04", "scope_id": "sw-rt04", "action": "outbox_list", "project_root": str(foreign)}
    )
    assert res["ok"] is False
    assert res["error_code"] == "forbidden"


# ── CRASH-06: Atomic write + CRLF-normalized SHA-256 ─────────────────────────


def test_crash06_atomic_write_and_crlf_sha(tmp_path: Path):
    m = _mods()
    bound = tmp_path / "bound"
    bound.mkdir()
    f = bound / "note.txt"
    f.write_text("hello\nworld\n", encoding="utf-8")
    db_path = tmp_path / "swarm_bus.db"
    _seed_bound_room(m["bus"], db_path, bound, scope_id="sw-c06", owner="sess_c06")

    conn = m["bus"].connect(db_path)
    try:
        res = m["routes_write"]._handle_inline_edit_payload(
            conn,
            m["bus"],
            "sw-c06",
            "sw-c06",
            "sess_c06",
            "sess_c06",
            {"path": "note.txt", "content": "line1\r\nline2\r\n"},
        )
        assert res["ok"] is True, res
        expected_sha = hashlib.sha256(b"line1\nline2\n").hexdigest()
        assert res["sha256"] == expected_sha
        # No leftover predictable .hsw-inline.tmp file
        assert not list(bound.glob("*.tmp"))
    finally:
        conn.close()


# ── RACE-04: Unlabelled sidecar entries never leak across rooms ──────────────


def test_race04_merge_session_map_drops_unlabelled_entries():
    m = _mods()
    dst: dict = {}
    src = {
        "sess_a": {"root_swarm_id": "sw-a", "updated_ts": 10.0},
        "sess_unknown": {"updated_ts": 20.0},
        "sess_b": {"root_swarm_id": "sw-b", "updated_ts": 30.0},
    }
    m["sidecar"]._merge_session_map(dst, src, room="sw-a", session_roots={})
    assert list(dst.keys()) == ["sess_a"]


# ── RACE-06: Per-room resync marker isolation ────────────────────────────────


def test_race06_per_room_resync_isolation():
    import asyncio

    async def _run():
        m = _mods()
        hub = m["hub_core"].EventHub()
        loop = asyncio.get_running_loop()
        _, q_a = hub.subscribe(root_swarm_id="sw-a", loop=loop, queue_maxsize=16)
        _, q_b = hub.subscribe(root_swarm_id="sw-b", loop=loop, queue_maxsize=16)
        hub.mark_resync_needed(reason="gap", dropped_type="step.updated", root_swarm_id="sw-b")

        hub.publish("board.post", root_swarm_id="sw-a", scope_id="sw-a")
        ev_a = await asyncio.wait_for(q_a.get(), timeout=1.0)
        assert not ev_a.get("resync"), "Swarm A must NOT consume Swarm B's resync marker"

        hub.publish("board.post", root_swarm_id="sw-b", scope_id="sw-b")
        ev_b = await asyncio.wait_for(q_b.get(), timeout=1.0)
        assert ev_b.get("resync") is True, "Swarm B must receive its own resync marker"

    asyncio.run(_run())


# ── RACE-11: _write_say rejects closing/cancelled & deduplicates idempotency ──


def test_race11_write_say_closing_and_idempotency(tmp_path: Path, monkeypatch):
    m = _mods()
    bound = tmp_path / "bound"
    bound.mkdir()
    db_path = tmp_path / "swarm_bus.db"
    _seed_bound_room(m["bus"], db_path, bound, scope_id="sw-r11", owner="sess_r11")

    monkeypatch.setattr(m["routes_write"]._auth, "_resolve_mutation_viewer_or_error", lambda *a, **kw: ("sess_r11", ("sess_r11",), None))
    monkeypatch.setattr(m["routes_write"]._auth, "_resolve_viewer_db", lambda *a, **kw: (db_path, "sess_r11", False))
    monkeypatch.setattr(m["routes_write"]._auth, "_rate_limited", lambda *a, **kw: None)
    monkeypatch.setattr(m["routes_write"]._auth, "_bus_module", lambda: m["bus"])
    monkeypatch.setattr(m["routes_write"]._auth, "_board_state", lambda: m["board_state"])

    r1 = m["routes_write"]._write_say(
        {"viewer": "sess_r11", "scope_id": "sw-r11", "action": "say", "body": "hi", "client_msg_id": "cid-123"}
    )
    r2 = m["routes_write"]._write_say(
        {"viewer": "sess_r11", "scope_id": "sw-r11", "action": "say", "body": "hi", "client_msg_id": "cid-123"}
    )
    assert r1["ok"] is True and r2["ok"] is True
    assert r1["message_id"] == r2["message_id"]

    for bad_state in ("closing", "cancelled", "closed"):
        conn = m["bus"].connect(db_path)
        try:
            conn.execute("UPDATE scopes SET state=? WHERE scope_id='sw-r11'", (bad_state,))
            conn.commit()
        finally:
            conn.close()
        r3 = m["routes_write"]._write_say(
            {"viewer": "sess_r11", "scope_id": "sw-r11", "action": "say", "body": f"late-{bad_state}"}
        )
        assert r3["ok"] is False, bad_state
        assert r3["error_code"] == "scope_closed", bad_state


# ── LEAK-02: Backend stale unsettled turn TTL eviction & LRU _root_bus_dirs ──


def test_leak02_stale_active_turn_ttl_and_bus_dir_cap(tmp_path: Path):
    m = _mods()
    store = m["live_stream"].LiveMemberStreamStore()
    old_ts = time.time() - 3600.0
    store._entries["stale-sess"] = {"session_id": "stale-sess", "phase": "streaming", "updated_ts": old_ts, "turn_started_ts": old_ts}
    store._active_turns["stale-sess"] = {"session_id": "stale-sess", "updated_ts": old_ts, "turn_started_ts": old_ts}
    with store._lock:
        store._evict_settled_locked()
    assert "stale-sess" not in store._active_turns
    assert store._entries["stale-sess"]["phase"] == "settled"

    for i in range(300):
        store.bind_bus_dir(str(tmp_path / f"d{i}"), root_swarm_id=f"sw-{i}")
    assert len(store._root_bus_dirs) <= 256
