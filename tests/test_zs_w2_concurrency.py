"""Wave ZS-W2 Lane W2-C: concurrency bounds, SSE blank-chat guard, localized netstat, SQLite retry & secret redaction."""
from __future__ import annotations

import asyncio
import sqlite3
import subprocess
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from _hooks import opt_in
from _hooks import post_tool
from _hooks import pre_tool
from _hooks import telemetry_budget as tb
from _hooks import tier3_oracle
from _stewards import canary_ledger
from _tools import common as tcommon
from dashboard import sse_shim


def test_s4b02_canary_ledger_retries_transient_busy_on_begin() -> None:
    calls = {"n": 0}

    class _FakeConn:
        in_transaction = False

        def execute(self, sql: str):
            assert sql == "BEGIN IMMEDIATE"
            calls["n"] += 1
            if calls["n"] < 3:
                raise sqlite3.OperationalError("database is locked")
            return None

    sp = canary_ledger._begin(_FakeConn())  # type: ignore[arg-type]
    assert sp == ""
    assert calls["n"] == 3


def test_s4b02_canary_ledger_file_db_enables_wal(tmp_path: Path) -> None:
    db_file = tmp_path / "canary_test.db"
    conn, must_close = canary_ledger._open(str(db_file))
    try:
        assert conn is not None
        assert must_close is True
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        assert str(mode).lower() == "wal"
    finally:
        if conn is not None:
            conn.close()


def test_s4b03_sse_shim_skips_foreign_room_events_on_blank_chat() -> None:
    snap_calls = {"n": 0}
    matched_calls = {"n": 0}

    def _fake_snap(*_a, **_kw):
        snap_calls["n"] += 1
        return ("comp", {"ok": True, "room": ""}, "", None)

    def _fake_match(ev, **_kw):
        matched_calls["n"] += 1
        return ev.get("owner_session") == "viewer_a"

    class _FakeHub:
        def __init__(self) -> None:
            self.q: asyncio.Queue[dict] = asyncio.Queue()

        def subscribe(self, **_kw):
            return "sub1", self.q

        def unsubscribe(self, _sid):
            return None

    async def _run() -> None:
        hub = _FakeHub()
        hub.q.put_nowait({"type": "board.post", "root_swarm_id": "foreign_room", "owner_session": "viewer_b"})

        class _FakeBoard:
            API_VERSION = 3

        with (
            patch.object(sse_shim._auth, "_board_state", return_value=_FakeBoard()),
            patch.object(sse_shim._auth, "_resolve_viewer_or_error", return_value=("viewer_a", ("viewer_a",), None)),
            patch.object(sse_shim, "_room_refusal", return_value=None),
            patch.object(sse_shim._auth, "_event_hub", return_value=(hub, None)),
            patch.object(sse_shim, "_sse_poll_snapshot", side_effect=_fake_snap),
            patch.object(sse_shim._ws_transport, "_hub_event_matches_viewer", side_effect=_fake_match),
            patch.object(sse_shim._ws_transport, "_lightweight_rev_sig", return_value=("sig1",)),
            patch.object(sse_shim._auth, "SSE_PING_S", 0.05),
            patch.object(sse_shim._auth, "SSE_RETRY_MS", 1000),
        ):
            resp = await sse_shim.events(None, viewer="viewer_a", swarm="", scope_id="")  # type: ignore[arg-type]
            agen = resp.body_iterator
            # Consume retry + initial snapshot
            f1 = await agen.__anext__()
            f2 = await agen.__anext__()
            assert "retry:" in str(f1)
            assert "event: state" in str(f2)
            # Next frame comes after processing the foreign event -> must be ping, NOT a re-snapshot
            frame = await asyncio.wait_for(agen.__anext__(), timeout=2.0)
            assert "ping" in str(frame)
            await agen.aclose()

    asyncio.run(_run())
    assert matched_calls["n"] >= 1
    assert snap_calls["n"] == 1


def test_s4b04_budget_phase_recorded_is_capped() -> None:
    with tb._BUDGET_RAM_LOCK:
        orig = dict(tb._BUDGET_PHASE_RECORDED)
        tb._BUDGET_PHASE_RECORDED.clear()
    try:
        with tb._BUDGET_RAM_LOCK:
            for i in range(tb._BUDGET_PHASE_CAP + 50):
                tb._set_budget_phase_recorded_locked(f"sc_{i}", "wrapup")
            assert len(tb._BUDGET_PHASE_RECORDED) <= tb._BUDGET_PHASE_CAP
    finally:
        with tb._BUDGET_RAM_LOCK:
            tb._BUDGET_PHASE_RECORDED.clear()
            tb._BUDGET_PHASE_RECORDED.update(orig)


def test_s4b04_git_integrity_escapes_is_capped() -> None:
    with pre_tool._GIT_INTEGRITY_LOCK:
        orig = dict(pre_tool._GIT_INTEGRITY_ESCAPES)
        pre_tool._GIT_INTEGRITY_ESCAPES.clear()
    try:
        for i in range(pre_tool._GIT_INTEGRITY_ESCAPES_CAP + 30):
            pre_tool._note_project_root_escape(f"lane_{i}", {"project_root": "/tmp", "paths": []})
        with pre_tool._GIT_INTEGRITY_LOCK:
            assert len(pre_tool._GIT_INTEGRITY_ESCAPES) <= pre_tool._GIT_INTEGRITY_ESCAPES_CAP
    finally:
        with pre_tool._GIT_INTEGRITY_LOCK:
            pre_tool._GIT_INTEGRITY_ESCAPES.clear()
            pre_tool._GIT_INTEGRITY_ESCAPES.update(orig)


def test_s4b04_scope_dev_server_pids_and_port_leases_are_capped() -> None:
    with tcommon._PORT_LEASE_LOCK:
        orig_pids = dict(tcommon._SCOPE_DEV_SERVER_PIDS)
        orig_leases = dict(tcommon._LANE_PORT_LEASES)
        tcommon._SCOPE_DEV_SERVER_PIDS.clear()
        tcommon._LANE_PORT_LEASES.clear()
    try:
        for i in range(tcommon._SCOPE_DEV_SERVER_PIDS_CAP + 20):
            tcommon.register_scope_dev_server_pid(f"sc_{i}", 10000 + i)
        with tcommon._PORT_LEASE_LOCK:
            assert len(tcommon._SCOPE_DEV_SERVER_PIDS) <= tcommon._SCOPE_DEV_SERVER_PIDS_CAP
        # _port_in_use_by_lease must work cleanly over snapshot
        tcommon._LANE_PORT_LEASES[("sc_x", "lane")] = {"port": 47123, "extra": 47124, "leased_ts": time.time()}
        assert tcommon._port_in_use_by_lease(47123) is True
        assert tcommon._port_in_use_by_lease(47999) is False
    finally:
        with tcommon._PORT_LEASE_LOCK:
            tcommon._SCOPE_DEV_SERVER_PIDS.clear()
            tcommon._SCOPE_DEV_SERVER_PIDS.update(orig_pids)
            tcommon._LANE_PORT_LEASES.clear()
            tcommon._LANE_PORT_LEASES.update(orig_leases)


def test_win01_dev_server_listeners_handles_localized_netstat() -> None:
    fake_out = "\n".join(
        [
            "  TCP    0.0.0.0:3000           0.0.0.0:0              ABHÖREN         4242",
            "  TCP    [::]:5173              [::]:0                 ÉCOUTE          5151",
            "  TCP    127.0.0.1:4000         127.0.0.1:52000        HERGESTELLT     9999",
        ]
    )
    cp = subprocess.CompletedProcess(["netstat", "-ano", "-p", "tcp"], 0, stdout=fake_out, stderr="")
    with (
        patch.object(tcommon.os, "name", "nt"),
        patch.object(tcommon, "_DEV_SERVER_LISTENERS", None),
        patch.object(tcommon.subprocess, "run", return_value=cp) as mock_run,
    ):
        table = tcommon._dev_server_listeners()
    assert table.get(4242) == {3000}
    assert table.get(5151) == {5173}
    assert 9999 not in table
    assert "creationflags" in mock_run.call_args.kwargs


def test_s4b06_title_executor_is_bounded() -> None:
    done = {"n": 0}
    opt_in._submit_title_task(lambda: done.__setitem__("n", done["n"] + 1))
    ex = opt_in._TITLE_EXECUTOR
    assert ex is not None
    assert getattr(ex, "_max_workers", 0) == 4


def test_ac05_tools_common_does_not_hijack_bare_sys_modules(tmp_path: Path) -> None:
    src = Path(tcommon.__file__).read_text(encoding="utf-8")
    assert "sys.modules[mod_suffix] = m" not in src
    assert "sys.modules[alias] = m" in src


def test_s4b04_spike_last_emit_ts_guarded() -> None:
    src = Path(tier3_oracle.__file__).read_text(encoding="utf-8")
    assert "len(_SPIKE_LAST_EMIT_TS) >= 512" in src


def test_sg04_post_tool_escape_note_redacts_secrets() -> None:
    src = Path(post_tool.__file__).read_text(encoding="utf-8")
    assert "redact_secrets" in src
