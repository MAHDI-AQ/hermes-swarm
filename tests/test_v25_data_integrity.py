"""v25 DATA-07 / DATA-06 integrity tests: audit-chain anchor + legacy sidecar fencing.

DATA-07 contract under test
---------------------------
``audit_chain_anchor`` (one row per database) persists ``(chain_count, head_seq,
head_hash)`` inside the same ``BEGIN IMMEDIATE`` transaction as every ``audit_append``.
Truncating the tail, truncating then appending a forged row, and rewriting a middle row
all fail closed with ``error_code = "audit_chain_tampered"`` on the full verifier
(``bus.audit_verify``) *and* on the board's warm incremental verifier
(``board_state._audit_verify_incremental``), including after a process restart. A clean
chain verifies green and carries a matching anchor.

DATA-06 contract under test
---------------------------
The legacy ``live_state.json`` mirror is admitted only when its writer PID is alive, and
its ``telemetry``/``active_turns``/``activity`` sections are room-filtered exactly like
per-writer shards. A dead writer's ``legacy_pid`` is never reported and another room's
telemetry is never merged into the room-scoped union.
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _dead_pid() -> int:
    """A PID that is guaranteed not to be running any more."""
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait(timeout=60)
    pid = int(proc.pid)
    assert not _pid_alive(pid), f"pid {pid} unexpectedly still alive"
    return pid


def _live_foreign_pid() -> int:
    """A real, live PID that is not this process (the parent test runner)."""
    ppid = int(os.getppid() or 0)
    assert ppid > 0 and ppid != os.getpid()
    return ppid


def _pid_alive(pid: int) -> bool:
    from _kit import load as _kit_load; event_hub = _kit_load("event_hub")

    return bool(event_hub._pid_is_alive(int(pid)))


def _open_ro(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _room_payload(
    pid: int,
    room: str,
    sessions: list[str],
    *,
    ts: float | None = None,
    rev: int = 7,
    cost: float = 1.0,
) -> dict[str, Any]:
    now = time.time() if ts is None else float(ts)
    turns: dict[str, Any] = {}
    activity: dict[str, Any] = {}
    for sid in sessions:
        turns[sid] = {
            "session_id": sid,
            "root_swarm_id": room,
            "scope_id": room,
            "phase": "tool_running",
            "active_tool_name": "pytest",
            "turn_started_ts": now,
            "updated_ts": now,
        }
        activity[sid] = {"phase": "tool_running", "tool": "pytest", "updated_ts": now}
    return {
        "pid": int(pid),
        "updated_ts": now,
        "live_rev": int(rev),
        "active_turns": turns,
        "streams": {},
        "activity": activity,
        "telemetry": {
            "scopes": {room: {"input_tokens": 10, "cost_usd": float(cost), "calls": 1}},
            "sessions": {sid: {"input_tokens": 10, "calls": 1} for sid in sessions},
        },
    }


def _write_legacy(bus_dir: Path, payload: dict[str, Any]) -> None:
    bus_dir.mkdir(parents=True, exist_ok=True)
    (bus_dir / "live_state.json").write_text(json.dumps(payload), encoding="utf-8")


def _write_shard(bus_dir: Path, pid: int, epoch: str, payload: dict[str, Any]) -> None:
    bus_dir.mkdir(parents=True, exist_ok=True)
    (bus_dir / f"live_state.{int(pid)}.{epoch}.json").write_text(json.dumps(payload), encoding="utf-8")


@pytest.fixture
def audit_room(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hh"))
    from _kit import load as _kit_load; board_state = _kit_load("board_state"); bus = _kit_load("bus")

    db = tmp_path / "audit" / "swarm_bus.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    conn = bus.connect(db)
    yield db, conn, bus, board_state
    try:
        bus.close_pooled(db)
    except Exception:
        pass


def _append_chain(bus: Any, conn: sqlite3.Connection, n: int) -> list[dict[str, Any]]:
    rows = []
    for i in range(1, n + 1):
        res = bus.audit_append(
            conn,
            "sw-audit-v25",
            actor_session="sess_audit_owner",
            role="primary",
            event_type=f"op.{i}",
            reason=f"step-{i}",
        )
        assert res.get("ok") is True, res
        rows.append(res)
    conn.commit()
    return rows


# ---------------------------------------------------------------------------
# DATA-07: clean chain + anchor
# ---------------------------------------------------------------------------


def test_data07_clean_chain_is_anchored_and_green(audit_room):
    db, conn, bus, board_state = audit_room
    rows = _append_chain(bus, conn, 6)

    res = bus.audit_verify(conn)
    assert res["verified"] is True, res
    assert res["entries"] == 6 and res["total_chain_entries"] == 6
    assert res["error_code"] == ""
    assert res["anchored"] is True
    assert res["anchor"]["chain_count"] == 6
    assert res["anchor"]["head_seq"] == rows[-1]["seq"]
    assert res["anchor"]["head_hash"] == rows[-1]["entry_hash"]
    assert res["anchor"]["generation"] >= 1
    assert res["anomalies"] == []

    # Production verification derives its receipt anchor from the database location.
    receipt = db.parent / "audit_receipts.jsonl"
    assert receipt.is_file()
    assert len([ln for ln in receipt.read_text(encoding="utf-8").splitlines() if ln.strip()]) == 6

    ro = _open_ro(db)
    try:
        board_state.clear_audit_cache()
        db_key, db_ino = board_state._conn_db_identity(ro)
        inc = board_state._audit_verify_incremental(ro, db_key=db_key, db_ino=db_ino)
        assert inc["verified"] is True and inc["entries"] == 6
        # Warm cache, unchanged chain: still green.
        inc2 = board_state._audit_verify_incremental(ro, db_key=db_key, db_ino=db_ino)
        assert inc2["verified"] is True and inc2["entries"] == 6
    finally:
        ro.close()


# ---------------------------------------------------------------------------
# DATA-07: truncation
# ---------------------------------------------------------------------------


def test_data07_truncation_fails_closed(audit_room):
    db, conn, bus, board_state = audit_room
    _append_chain(bus, conn, 6)

    conn.execute("DELETE FROM audit_chain WHERE seq > 4")
    conn.commit()

    full = bus.audit_verify(conn)
    assert full["verified"] is False
    assert full["entries"] == 4
    assert full["error_code"] == "audit_chain_tampered"
    assert "chain_truncated" in full["anomalies"], full["anomalies"]

    ro = _open_ro(db)
    try:
        board_state.clear_audit_cache()
        db_key, db_ino = board_state._conn_db_identity(ro)
        inc = board_state._audit_verify_incremental(ro, db_key=db_key, db_ino=db_ino)
        assert inc["verified"] is False
        assert inc["error_code"] == "audit_chain_tampered"
        assert inc["anomalies"]
    finally:
        ro.close()


def test_data07_truncate_then_append_fails_closed(audit_room):
    db, conn, bus, board_state = audit_room
    _append_chain(bus, conn, 6)

    # 1) The writer itself refuses to extend a truncated chain (fail closed, no row).
    conn.execute("DELETE FROM audit_chain WHERE seq > 4")
    conn.commit()
    refused = bus.audit_append(conn, "sw-audit-v25", actor_session="sess_audit_owner", event_type="forged")
    assert refused.get("ok") is False
    assert refused.get("error_code") == "audit_chain_tampered"
    assert refused.get("anomalies")
    assert int(conn.execute("SELECT COUNT(*) FROM audit_chain").fetchone()[0]) == 4

    # 2) A forged row injected straight into SQL (the realistic attacker) is detected by
    #    both anchors: the persisted (count, head) anchor and the JSONL receipt.
    last = conn.execute("SELECT seq, entry_hash FROM audit_chain ORDER BY seq DESC LIMIT 1").fetchone()
    conn.execute(
        "INSERT INTO audit_chain(ts, scope_id, epoch_num, actor_session, role, event_type, tool_name,"
        " args_sha256, decision, reason, cost_usd, prev_hash, entry_hash)"
        " VALUES(?, ?, 0, ?, 'coder', 'forged', '', '', 'allow', 'forged', 0.0, ?, ?)",
        (time.time(), "sw-audit-v25", "sess_intruder", str(last["entry_hash"]), "f" * 64),
    )
    conn.commit()

    full = bus.audit_verify(conn)
    assert full["verified"] is False
    assert full["error_code"] == "audit_chain_tampered"
    assert full["total_chain_entries"] == 5
    assert any(
        a.startswith(("chain_extended", "chain_head_hash_mismatch", "chain_head_seq_mismatch", "seq_gap"))
        for a in full["anomalies"]
    ), full["anomalies"]
    assert any(a.startswith("receipt_mismatch_seq_") for a in full["anomalies"]), full["anomalies"]

    ro = _open_ro(db)
    try:
        board_state.clear_audit_cache()
        db_key, db_ino = board_state._conn_db_identity(ro)
        inc = board_state._audit_verify_incremental(ro, db_key=db_key, db_ino=db_ino)
        assert inc["verified"] is False and inc["error_code"] == "audit_chain_tampered"
    finally:
        ro.close()


# ---------------------------------------------------------------------------
# DATA-07: middle rewrite (cold + warm cache) and typed error
# ---------------------------------------------------------------------------


def test_data07_middle_rewrite_fails_closed_warm_and_cold(audit_room):
    db, conn, bus, board_state = audit_room
    _append_chain(bus, conn, 6)

    ro = _open_ro(db)
    try:
        board_state.clear_audit_cache()
        db_key, db_ino = board_state._conn_db_identity(ro)
        primed = board_state._audit_verify_incremental(ro, db_key=db_key, db_ino=db_ino)
        assert primed["verified"] is True

        conn.execute("UPDATE audit_chain SET reason='tampered' WHERE seq=3")
        conn.commit()

        # Warm cache: the anchor is unchanged by a field rewrite, so the data_version
        # witness must invalidate the cache and force a full re-hash.
        warm = board_state._audit_verify_incremental(ro, db_key=db_key, db_ino=db_ino)
        assert warm["verified"] is False
        assert warm["error_code"] == "audit_chain_tampered"
        assert any(a.startswith("hash_mismatch_seq_") for a in warm["anomalies"]), warm["anomalies"]

        board_state.clear_audit_cache()
        cold = board_state._audit_verify_incremental(ro, db_key=db_key, db_ino=db_ino)
        assert cold["verified"] is False
    finally:
        ro.close()

    full = bus.audit_verify(conn)
    assert full["verified"] is False
    assert full["broken_seq"] == 3
    assert full["error_code"] == "audit_chain_tampered"

    with pytest.raises(bus.AuditChainTamperedError) as excinfo:
        bus.audit_verify_strict(conn)
    assert excinfo.value.error_code == "audit_chain_tampered"
    assert excinfo.value.as_dict()["verified"] is False


# ---------------------------------------------------------------------------
# DATA-07: restart + missing anchor
# ---------------------------------------------------------------------------


def test_data07_restart_keeps_anchor_verdict(audit_room):
    db, conn, bus, board_state = audit_room
    _append_chain(bus, conn, 6)

    # Clean chain survives a restart (fresh connection + cold caches) and stays green.
    bus.close_pooled(db)
    board_state.clear_audit_cache()
    conn2 = bus.connect(db)
    try:
        clean = bus.audit_verify(conn2)
        assert clean["verified"] is True and clean["anchored"] is True

        conn2.execute("DELETE FROM audit_chain WHERE seq > 3")
        conn2.commit()
    finally:
        bus.close_pooled(db)

    board_state.clear_audit_cache()
    conn3 = bus.connect(db)
    try:
        after = bus.audit_verify(conn3)
        assert after["verified"] is False
        assert after["error_code"] == "audit_chain_tampered"
        assert "chain_truncated" in after["anomalies"]

        ro = _open_ro(db)
        try:
            db_key, db_ino = board_state._conn_db_identity(ro)
            inc = board_state._audit_verify_incremental(ro, db_key=db_key, db_ino=db_ino)
            assert inc["verified"] is False
        finally:
            ro.close()
    finally:
        bus.close_pooled(db)


def test_data07_missing_anchor_is_unverified(audit_room):
    db, conn, bus, board_state = audit_room
    _append_chain(bus, conn, 3)

    # Deleting the anchor row removes the ability to prove non-truncation -> fail closed.
    conn.execute("DROP TABLE audit_chain_anchor")
    conn.commit()

    full = bus.audit_verify(conn)
    assert full["verified"] is False
    assert full["error_code"] == "audit_anchor_missing"
    assert "audit_anchor_missing" in full["anomalies"]

    ro = _open_ro(db)
    try:
        board_state.clear_audit_cache()
        db_key, db_ino = board_state._conn_db_identity(ro)
        inc = board_state._audit_verify_incremental(ro, db_key=db_key, db_ino=db_ino)
        assert inc["verified"] is False
        assert inc["error_code"] == "audit_anchor_missing"
    finally:
        ro.close()

    # The explicit re-anchor escape hatch re-seeds only a hash-consistent chain.
    reanchored = bus.audit_chain_reanchor(conn, reason="test restore")
    assert reanchored["ok"] is True, reanchored
    assert bus.audit_verify(conn)["verified"] is True


# ---------------------------------------------------------------------------
# DATA-06: legacy live_state.json room + PID fencing
# ---------------------------------------------------------------------------


def test_data06_legacy_union_fences_dead_writer_and_foreign_room(tmp_path: Path):
    from _kit import load as _kit_load; event_hub = _kit_load("event_hub")

    bus_dir = tmp_path / "bus"
    bus_dir.mkdir()
    dead = _dead_pid()

    # 1) A dead writer's mirror contributes nothing at all.
    _write_legacy(bus_dir, _room_payload(dead, "sw-room-b", ["sess-b"], cost=99.0))
    assert event_hub.read_live_state_union(bus_dir, root_swarm_id="sw-room-a") is None

    # 2) A live writer's mirror for another room is admitted but room-filtered.
    live = _live_foreign_pid()
    _write_legacy(bus_dir, _room_payload(live, "sw-room-b", ["sess-b"], cost=99.0))
    merged = event_hub.read_live_state_union(bus_dir, root_swarm_id="sw-room-a")
    assert merged is not None
    assert merged["legacy_pid"] == live
    assert merged["legacy_status"] == "merged"
    assert merged["active_turns"] == {}
    assert merged["activity"] == {}
    assert "sw-room-b" not in merged["telemetry"]["scopes"]
    assert merged["telemetry"]["scopes"] == {}
    assert merged["telemetry"]["sessions"] == {}

    # 3) Same mirror read as its own room still merges (negative control).
    mine = event_hub.read_live_state_union(bus_dir, root_swarm_id="sw-room-b")
    assert mine is not None
    assert set(mine["active_turns"]) == {"sess-b"}
    assert set(mine["telemetry"]["scopes"]) == {"sw-room-b"}
    assert mine["telemetry"]["scopes"]["sw-room-b"]["cost_usd"] == 99.0

    # 4) A dead mirror must never report its pid, even when a live shard is the only source.
    _write_legacy(bus_dir, _room_payload(dead, "sw-room-a", ["sess-dead"], cost=50.0))
    _write_shard(bus_dir, live, "777", _room_payload(live, "sw-room-a", ["sess-live"], cost=2.0))
    union = event_hub.read_live_state_union(bus_dir, root_swarm_id="sw-room-a")
    assert union is not None
    assert union["legacy_pid"] == 0
    assert union["legacy_status"] == "dead_pid"
    assert union["legacy_fenced"] is True
    assert set(union["active_turns"]) == {"sess-live"}
    assert "sess-dead" not in union["active_turns"]
    assert set(union["telemetry"]["scopes"]) == {"sw-room-a"}
    assert union["telemetry"]["scopes"]["sw-room-a"]["cost_usd"] == 2.0


def test_data06_legacy_sidecar_reader_room_and_pid_fence(tmp_path: Path):
    from _kit import load as _kit_load; event_hub = _kit_load("event_hub")

    bus_dir = tmp_path / "bus"
    bus_dir.mkdir()
    dead = _dead_pid()

    _write_legacy(bus_dir, _room_payload(dead, "sw-room-a", ["sess-a"], cost=5.0))
    assert event_hub.read_live_state_sidecar(bus_dir, require_alive=True) is None

    live = _live_foreign_pid()
    _write_legacy(bus_dir, _room_payload(live, "sw-room-b", ["sess-b"], cost=99.0))
    raw = event_hub.read_live_state_sidecar(bus_dir)
    assert raw is not None and raw["pid"] == live
    filtered = event_hub.read_live_state_sidecar(
        bus_dir, root_swarm_id="sw-room-a", require_alive=True, exclude_pid=0
    )
    assert filtered is not None
    assert filtered["active_turns"] == {}
    assert filtered["telemetry"]["scopes"] == {}
    assert filtered["legacy_pid"] == live
    # Reading the writer's own room keeps the data.
    kept = event_hub.read_live_state_sidecar(bus_dir, root_swarm_id="sw-room-b", require_alive=True)
    assert kept is not None and set(kept["telemetry"]["scopes"]) == {"sw-room-b"}
    # Excluding the writer pid drops the mirror entirely.
    assert event_hub.read_live_state_sidecar(bus_dir, exclude_pid=live) is None


def test_data06_board_fallback_fences_legacy_mirror(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from _kit import load as _kit_load; board_state = _kit_load("board_state")

    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hh"))
    bus_dir = tmp_path / "bus"
    bus_dir.mkdir()
    db_key = str(bus_dir / "swarm_bus.db")
    (bus_dir / "swarm_bus.db").write_bytes(b"")
    dead = _dead_pid()
    live = _live_foreign_pid()

    # Dead writer's mirror is refused by the cross-process board reader.
    _write_legacy(bus_dir, _room_payload(dead, "sw-room-a", ["sess-dead"], cost=50.0))
    assert board_state._read_cross_process_sidecar(db_key, os.getpid(), "sw-room-a") is None

    # Live writer, foreign room: merged envelope must not leak the other room's telemetry.
    _write_legacy(bus_dir, _room_payload(live, "sw-room-b", ["sess-b"], cost=99.0))
    foreign = board_state._read_cross_process_sidecar(db_key, os.getpid(), "sw-room-a")
    assert foreign is None or "sw-room-b" not in (foreign.get("telemetry") or {}).get("scopes", {})

    # Live writer, same room: still merges (negative control).
    _write_legacy(bus_dir, _room_payload(live, "sw-room-a", ["sess-a"], cost=3.0))
    mine = board_state._read_cross_process_sidecar(db_key, os.getpid(), "sw-room-a")
    assert mine is not None
    assert set(mine["active_turns"]) == {"sess-a"}
    assert set(mine["telemetry"]["scopes"]) == {"sw-room-a"}
    assert mine["telemetry"]["scopes"]["sw-room-a"]["cost_usd"] == 3.0
