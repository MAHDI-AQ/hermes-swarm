"""Wave 2A (v0.36.0) — Explicit scope hook registry, bus SQL SSOT, pool fast-path, and schema DDL dedup."""

from __future__ import annotations

import logging
import re
import sqlite3
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import bus  # noqa: E402
import store_schema  # noqa: E402
from _bus import pool as bus_pool  # noqa: E402
from _bus import scopes as bus_scopes  # noqa: E402
from _hooks import lifecycle  # noqa: E402
from _hooks import live_wiring  # noqa: E402
from _host import quota_bridge  # noqa: E402
from _runner import wait_member  # noqa: E402


# ── 1. Explicit scope lifecycle hook registry ────────────────────────────────


def test_scope_hook_registry_idempotent_and_logs_warnings(tmp_path, caplog):
    db_file = tmp_path / "hooks.db"
    conn = bus.connect(db_file)
    events: list[str] = []

    def _bad_hook(_conn: Any, **_kw: Any) -> None:
        raise RuntimeError("hook boom")

    def _good_open_v1(_conn: Any, *, scope_id: str = "", **_kw: Any) -> None:
        events.append(f"v1:{scope_id}")

    def _good_open_v2(_conn: Any, *, scope_id: str = "", **_kw: Any) -> None:
        events.append(f"v2:{scope_id}")

    try:
        bus.register_scope_hook("post_open", _good_open_v1, name="test_open")
        # Re-registering same name replaces instead of stacking.
        bus.register_scope_hook("post_open", _good_open_v2, name="test_open")
        bus.register_scope_hook("post_open", _bad_hook, name="test_bad")
        with pytest.raises(ValueError):
            bus.register_scope_hook("bogus_event", _good_open_v1)
        with pytest.raises(TypeError):
            bus.register_scope_hook("post_open", "not-callable")  # type: ignore[arg-type]

        with caplog.at_level(logging.WARNING, logger="hermes_swarm.bus.scopes"):
            sc = bus.scope_open(
                conn,
                root_swarm_id="sw-hk",
                owner_session="own-hk",
                tier="B",
                vision_anchor="test hooks",
                scope_id="sw-hk",
            )
        assert sc["scope_id"] == "sw-hk"
        assert events == ["v2:sw-hk"]
        assert any("hook boom" in rec.getMessage() for rec in caplog.records)

        # post_close fires cleanly and allows attaching report metadata.
        close_hits: list[str] = []

        def _on_close(_conn: Any, *, scope_id: str = "", result: Any = None, **_kw: Any) -> None:
            close_hits.append(scope_id)
            if isinstance(result, dict):
                result["live_hooks"] = {"ok": True, "marker": "from_hook"}

        bus.register_scope_hook("post_close", _on_close, name="test_close")
        cres = bus.scope_close(conn, "sw-hk", summary="done", closed_by="own-hk", force=True)
        assert cres["closed"] is True
        assert close_hits == ["sw-hk"]
        assert cres["live_hooks"] == {"ok": True, "marker": "from_hook"}

        # post_cancel fires on scope_cancel.
        cancel_hits: list[str] = []
        bus.scope_open(conn, root_swarm_id="sw-hk-c", owner_session="own-hk", scope_id="sw-hk-c")
        bus.register_scope_hook(
            "post_cancel",
            lambda _c, scope_id="", **_kw: cancel_hits.append(scope_id),
            name="test_cancel",
        )
        bus.scope_cancel(conn, "sw-hk-c", reason="stop")
        assert cancel_hits == ["sw-hk-c"]
    finally:
        for nm in ("test_open", "test_bad"):
            bus.unregister_scope_hook("post_open", nm)
        bus.unregister_scope_hook("post_close", "test_close")
        bus.unregister_scope_hook("post_cancel", "test_cancel")
        bus.close_pooled(db_file)


def test_install_live_v295_scope_hooks_uses_registry_not_monkey_patch(tmp_path, monkeypatch):
    # Ensure functions on bus are NOT wrapped by _install_live_v295_scope_hooks.
    orig_open = bus_scopes.scope_open
    orig_close = bus_scopes.scope_close
    orig_cancel = bus_scopes.scope_cancel
    orig_get_or_open = bus_scopes.scope_get_or_open_root
    calls: list[tuple[str, str]] = []

    fake_lw = SimpleNamespace(
        apply_launch_envelope_to_scope=lambda _conn, sc: calls.append(("open", str((sc or {}).get("scope_id") or ""))),
        run_close_time_hooks=lambda _conn, sid, result=None, cancelled=False: (
            calls.append(("cancel" if cancelled else "close", sid)) or {"ok": True, "cancelled": cancelled}
        ),
    )
    monkeypatch.setattr(lifecycle, "_live_wiring_module", lambda: fake_lw)

    assert lifecycle._install_live_v295_scope_hooks() is True
    assert lifecycle._install_live_v295_scope_hooks() is True  # idempotent
    # Underlying bus functions must remain unwrapped.
    assert bus.scope_open is orig_open
    assert bus.scope_close is orig_close
    assert bus.scope_cancel is orig_cancel
    assert bus.scope_get_or_open_root is orig_get_or_open
    assert not hasattr(bus, "_live_v295_scope_hooks_installed")

    db_file = tmp_path / "v295.db"
    conn = bus.connect(db_file)
    try:
        bus.scope_open(conn, root_swarm_id="sw-v295", owner_session="own-v", scope_id="sw-v295")
        assert calls == [("open", "sw-v295")]
        res = bus.scope_close(conn, "sw-v295", summary="done", closed_by="own-v", force=True)
        assert res["live_hooks"] == {"ok": True, "cancelled": False}
        assert calls == [("open", "sw-v295"), ("close", "sw-v295")]
    finally:
        bus.close_pooled(db_file)


# ── 2. write_close_capsule logs warnings on sqlite3.Error ────────────────────


def test_write_close_capsule_logs_sqlite_errors(caplog):
    class _FailingConn:
        def execute(self, sql: str, _params: Any = ()) -> Any:
            if "INSERT OR REPLACE INTO member_snapshots" in sql:
                raise sqlite3.OperationalError("member_snapshots locked")
            if "UPDATE scopes SET close_capsule_json" in sql:
                raise sqlite3.OperationalError("scopes locked")
            return None

    cap = {
        "scope_id": "sw-cap",
        "root_swarm_id": "sw-cap",
        "captured_ts": 100.0,
        "members": [{"session": "s-1", "role": "coder"}],
        "member_digest": {"s-1": {"x": 1}},
    }
    with caplog.at_level(logging.WARNING, logger="hermes_swarm.bus.scopes"):
        wrote = bus_scopes.write_close_capsule(_FailingConn(), cap)  # type: ignore[arg-type]
    assert wrote == 0
    msgs = [r.getMessage() for r in caplog.records]
    assert any("member_snapshots locked" in m for m in msgs)
    assert any("scopes locked" in m for m in msgs)


# ── 3. live_wiring RSI fallback, warning log, duration, and idle delegation ──


def test_live_wiring_rsi_shadow_fallback_logs_warning_and_delegates_idle(tmp_path, monkeypatch, caplog):
    proj = tmp_path / "proj"
    proj.mkdir()
    db_file = tmp_path / "lw.db"
    conn = bus.connect(db_file)
    dispatched_modes: list[str] = []
    delegated_idle: list[str] = []

    class _FakeDisp:
        @staticmethod
        def hydrate_steward_event(_c, _s, scope_id, project_root, **kw):
            return {"scope_id": scope_id, "project_root": project_root, **kw}

        @staticmethod
        def evaluate_triggers(_ev):
            return [{"steward": "kaizen", "trigger": "test"}]

        @staticmethod
        def _register_idle(_ctx, _task):
            delegated_idle.append("registered")
            return True

        @staticmethod
        def dispatch(_ctx, _ev, *, project_root="", conn=None, config=None, defer=False):
            dispatched_modes.append(str((config or {}).get("rsi_mode") or ""))
            raise RuntimeError("inline shadow boom")

    orig_mod = live_wiring._mod

    def _fake_mod(name: str):
        if name == "_stewards.warden":
            return None  # force fallback default
        if name == "_stewards.dispatcher":
            return _FakeDisp
        return orig_mod(name)

    monkeypatch.setattr(live_wiring, "_mod", _fake_mod)
    monkeypatch.setattr(live_wiring, "_runtime_cfg", lambda: {})
    monkeypatch.setattr(live_wiring, "_STEWARD_IDLE_REGISTERED", False)

    class _SimpleIdleCtx:
        def register_idle_task(self, name, fn):
            pass

    try:
        bus.scope_open(conn, root_swarm_id="sw-lw", owner_session="own-lw", scope_id="sw-lw")
        with caplog.at_level(logging.WARNING, logger="hermes_swarm.live_wiring"):
            res = live_wiring.steward_post_close_dispatch(
                conn, {"owner_session": "own-lw"}, "sw-lw", str(proj), ctx=_SimpleIdleCtx(), verified=True
            )
        assert res["ok"] is True
        assert res["mode"] == "shadow"
        assert dispatched_modes == ["shadow"]
        assert delegated_idle == ["registered"]
        assert "inline_duration_ms" in res and res["inline_duration_ms"] >= 0.0
        assert any("inline shadow boom" in r.getMessage() for r in caplog.records)
    finally:
        bus.close_pooled(db_file)


def test_apply_launch_envelope_uses_bus_helper_no_raw_sql(tmp_path, monkeypatch):
    db_file = tmp_path / "env.db"
    conn = bus.connect(db_file)
    try:
        bus.scope_open(conn, root_swarm_id="sw-env", owner_session="own-env", scope_id="sw-env")
        live_wiring._PENDING_LAUNCH_ENVELOPES["own-env"] = {
            "token_envelope": 50000,
            "spawn_envelope": 3,
        }
        # Missing helper fails closed instead of running raw UPDATE scopes.
        monkeypatch.setattr(live_wiring._rs, "_bus_mod", lambda: SimpleNamespace())
        res_missing = live_wiring.apply_launch_envelope_to_scope(
            conn, {"scope_id": "sw-env", "owner_session": "own-env", "budget_json": "{}"}
        )
        assert res_missing["applied"] is False
        assert res_missing["reason"] == "bus_helper_unavailable"

        # With real bus helper, budget_json updates atomically.
        live_wiring._PENDING_LAUNCH_ENVELOPES["own-env"] = {
            "token_envelope": 50000,
            "spawn_envelope": 3,
        }
        monkeypatch.setattr(live_wiring._rs, "_bus_mod", lambda: bus)
        res_ok = live_wiring.apply_launch_envelope_to_scope(
            conn, {"scope_id": "sw-env", "owner_session": "own-env", "budget_json": "{}"}
        )
        assert res_ok["applied"] is True
        row = bus.scope_get(conn, "sw-env")
        assert row is not None and "50000" in str(row["budget_json"])
    finally:
        bus.close_pooled(db_file)


# ── 4. quota_bridge, wait_member & routes_write raw SQL removal ─────────────


def test_quota_bridge_refuses_raw_sql_fallback(tmp_path, caplog):
    db_file = tmp_path / "qb.db"
    conn = bus.connect(db_file)
    try:
        bus.scope_open(conn, root_swarm_id="sw-qb", owner_session="own-qb", scope_id="sw-qb")
        broken_bus = SimpleNamespace()
        with caplog.at_level(logging.WARNING):
            assert quota_bridge._write_watchdog_state(conn, broken_bus, "sw-qb", {"x": 1}) is False
            assert quota_bridge._set_watchdog_muted(conn, broken_bus, "sw-qb", True) is False
        row = bus.scope_get(conn, "sw-qb")
        assert row is not None
        assert int(row["watchdog_muted"] or 0) == 0
        assert any("refusing raw SQL fallback" in r.getMessage() for r in caplog.records)
    finally:
        bus.close_pooled(db_file)


def test_wait_member_cancel_does_not_fake_success_and_uses_bus_helpers(tmp_path, caplog):
    db_file = tmp_path / "wm.db"
    conn = bus.connect(db_file)
    try:
        bus.scope_open(conn, root_swarm_id="sw-wm", owner_session="own-wm", scope_id="sw-wm")
        bus.roster_upsert(conn, "sw-wm", "child-wm", role_name="maker", role_profile="coder", subagent_id="sub-1", state="active")

        class _BoomCtx:
            def dispatch_tool(self, _name: str, _args: dict[str, Any]) -> Any:
                raise RuntimeError("stop RPC failed")

        with caplog.at_level(logging.WARNING, logger="hermes_swarm.runner.wait_member"):
            res = wait_member.wake_member(_BoomCtx(), conn, "sw-wm", "child-wm", "cancel", by_session="own-wm")
        assert res["cancelled"] is False
        assert any("stop RPC failed" in r.getMessage() for r in caplog.records)
        m = bus.member_row(conn, "sw-wm", "child-wm")
        assert m is not None and m["state"] == "cancelled"

        # roster_mark_active(revive=True) transitions back on open scope and writes audit.
        bus.roster_retire(conn, "sw-wm", "child-wm", "done")
        assert bus.roster_mark_active(conn, "sw-wm", "child-wm", revive=True) == 1
        m2 = bus.member_row(conn, "sw-wm", "child-wm")
        assert m2 is not None and m2["state"] == "active"

        # roster_mark_paused & roster_resume_paused work cleanly.
        assert bus.roster_mark_paused(conn, "sw-wm", "child-wm") == 1
        assert bus.member_row(conn, "sw-wm", "child-wm")["state"] == "paused"
        assert bus.roster_resume_paused(conn, "sw-wm", "child-wm") == 1
        assert bus.member_row(conn, "sw-wm", "child-wm")["state"] == "active"

        # Closing scope blocks revival via roster_mark_active(revive=True).
        bus.roster_retire(conn, "sw-wm", "child-wm", "done")
        bus.scope_close(conn, "sw-wm", summary="done", closed_by="own-wm", force=True)
        assert bus.roster_mark_active(conn, "sw-wm", "child-wm", revive=True) == 0
        assert bus.member_row(conn, "sw-wm", "child-wm")["state"] == "retired"
    finally:
        bus.close_pooled(db_file)


def test_routes_write_has_no_raw_step_or_roster_commit_fallbacks():
    src = (REPO_ROOT / "dashboard" / "routes_write.py").read_text(encoding="utf-8")
    assert "UPDATE steps SET status=" not in src
    assert "UPDATE roster SET state='paused'" not in src
    assert "UPDATE roster SET state='active'" not in src
    assert "bus.step_control unavailable" in src
    assert "roster_mark_paused" in src
    assert "roster_resume_paused" in src


# ── 5. SQLite pool fast-path TTL ─────────────────────────────────────────────


def test_pool_connect_fast_path_skips_redundant_probes_and_recovers_on_swap(tmp_path, monkeypatch):
    db_file = tmp_path / "pool.db"
    c1 = bus.connect(db_file)
    try:
        calls = 0
        orig_sig = bus_pool._db_schema_sig

        def _counting_sig(conn: Any, path: Any):
            nonlocal calls
            calls += 1
            return orig_sig(conn, path)

        monkeypatch.setattr(bus_pool, "_db_schema_sig", _counting_sig)
        # Cached connect within TTL should skip _db_schema_sig probe completely.
        c2 = bus.connect(db_file)
        assert c2 is c1
        assert calls == 0

        # Once TTL expires, probe fires and still returns the healthy handle.
        monkeypatch.setattr(c1, "_hsw_last_sig_check_ts", time.monotonic() - (bus_pool._SIG_CHECK_TTL_S + 1.0))
        c3 = bus.connect(db_file)
        assert c3 is c1
        assert calls == 1

        # If connection was marked disposed, fast-path is bypassed and a fresh handle is created.
        setattr(c1, "_hsw_disposed", True)
        c4 = bus.connect(db_file)
        assert c4 is not c1
    finally:
        bus.close_pooled(db_file)


# ── 6. store_schema.py DDL deduplication ─────────────────────────────────────


def test_store_schema_deduplicates_eight_core_create_tables():
    src = (REPO_ROOT / "store_schema.py").read_text(encoding="utf-8")
    deduped = (
        "facts",
        "artifact_annotations",
        "reviews",
        "claim_history",
        "worktrees",
        "scope_counters",
        "runtime_kv",
        "member_snapshots",
    )
    for tbl in deduped:
        hits = re.findall(rf"CREATE TABLE IF NOT EXISTS\s+{re.escape(tbl)}\b", src)
        assert len(hits) == 1, f"{tbl} appeared {len(hits)} times in store_schema.py"

    conn = sqlite3.connect(":memory:")
    try:
        store_schema.ensure_schema(conn)
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        for tbl in deduped:
            assert tbl in tables
    finally:
        conn.close()
