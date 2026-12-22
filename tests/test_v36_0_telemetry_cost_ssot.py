"""v0.36.0 Lane 1A (Telemetry & Cost SSOT) failing-first regression tests.

Covers:
1. EL-27 regression: post_api_request must never clobber LIVE_TELEMETRY steps accumulated from tool_calls.
2. LIVE_TELEMETRY O(1) bounded session -> latest_key index credits the session's active (scope, step)
   bucket instead of the first matching bucket under a linear lock scan, and evicts cleanly.
3. _state_db_session_cost routes strictly through _host/sdk_compat.StateReader (zero raw sqlite3.connect).
4. Unified cache_read_tokens / total_tokens / cost formula across telemetry_budget & telemetry_shared:
   - non-Anthropic input_tokens including cache_read_tokens is not double-counted in LIVE_TELEMETRY
   - explicit uncached_tokens does not raise UnboundLocalError
   - post_api_request does not re-run _compute_api_request_cost_usd when compute_cost_breakdown returns None
   - telemetry_shared honors reported_cost_usd / estimated_api_equiv_usd when cost_usd is 0.0
5. EL-25: _bus/lineage.py catalog_sync_scope never falls back to summing audit_chain (_audit_cost removed).
"""

from __future__ import annotations

import ast
import json
import sqlite3
import threading
import types
from pathlib import Path
from typing import Any

import pytest

from _board import telemetry_shared as _ts
from _bus import lineage as _lineage
from _hooks import config as _hooks_config
from _hooks import telemetry_budget as _tb
from _hooks import telemetry_store as _store
import bus as _bus


def _reset_live_store() -> None:
    with _store.LIVE_TELEMETRY_LOCK:
        _store.LIVE_TELEMETRY.clear()
        idx = getattr(_store, "_SESSION_LATEST_KEY", None)
        if idx is not None:
            idx.clear()


def test_post_api_request_preserves_live_tool_call_steps_and_normalizes_tokens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _reset_live_store()
    sid = "sess-v36-steps"
    root = "sw-v36-steps"
    try:
        # Seed bucket with 5 tool calls (steps=5) and 1 prior API call.
        with _store.LIVE_TELEMETRY_LOCK:
            ent = _store._telemetry_entry(root, root, 2, sid, model="gpt-5", provider="openai")
            ent["api_calls"] = 1
            ent["calls"] = 1
            ent["tool_calls"] = 5
            ent["steps"] = 5

        monkeypatch.setattr(_tb._rs, "_is_in_ram_swarm_maps", lambda _s: True)
        monkeypatch.setattr(_tb._rs, "_resolve_telemetry_target", lambda _s: (root, root, 2, sid))
        monkeypatch.setattr(_tb._rs, "_bump_live_rev", lambda: 1)
        monkeypatch.setattr(_tb._rs, "_publish_telemetry_delta", lambda *_a, **_kw: None)
        monkeypatch.setattr(_tb._rs, "_loop_driver", lambda: None)
        monkeypatch.setattr(_tb, "_note_post_api_budget", lambda *_a, **_kw: None)

        recorded_spans: list[dict[str, Any]] = []
        monkeypatch.setattr(
            _tb,
            "_check_budget_and_record_span",
            lambda _sid, _coords, **kw: recorded_spans.append(kw),
        )
        finops_calls: list[tuple[Any, ...]] = []
        monkeypatch.setattr(
            _tb,
            "_record_finops_request_usage",
            lambda *a, **kw: finops_calls.append(a),
        )
        reprice_calls: list[Any] = []
        monkeypatch.setattr(
            _tb._rs,
            "_compute_api_request_cost_usd",
            lambda *a, **kw: reprice_calls.append((a, kw)),
        )
        monkeypatch.setattr(_tb._rs, "_state_db_session_cost", lambda _sids: 0.42)
        monkeypatch.setattr(
            _tb,
            "compute_cost_breakdown",
            lambda *a, **kw: {"reported_cost_usd": None, "estimated_api_equiv_usd": None},
        )

        # Non-Anthropic usage where input_tokens (1000) INCLUDES cache_read_tokens (800).
        # Also include reasoning_tokens (50) and explicit uncached_tokens (350) to catch
        # both double-counting AND the UnboundLocalError on base_in.
        _tb._on_post_api_request_inner(
            session_id=sid,
            model="gpt-5",
            provider="openai",
            usage={
                "input_tokens": 1000,
                "cache_read_tokens": 800,
                "cache_write_tokens": 0,
                "output_tokens": 150,
                "reasoning_tokens": 50,
                "uncached_tokens": 350,
            },
        )

        snap = _store.get_live_telemetry(root)["sessions"][sid]
        # EL-27: api_calls is 2, tool_calls is 5 -> steps MUST remain 5 (not clobbered to 2).
        assert snap["api_calls"] == 2
        assert snap["calls"] == 2
        assert snap["tool_calls"] == 5
        assert snap["steps"] == 5
        # Uncached input stored cleanly: 1000 - 800 = 200 (never 1000!).
        assert snap["input_tokens"] == 200
        assert snap["cache_read_tokens"] == 800
        assert snap["output_tokens"] == 150
        # Cost came from _state_db_session_cost without redundant _compute_api_request_cost_usd call.
        assert snap["cost_usd"] == pytest.approx(0.42)
        assert reprice_calls == [], "post_api_request must not re-run _compute_api_request_cost_usd"
        # Span recording MUST fire (no UnboundLocalError when uncached_tokens is explicit)
        # and align total_tokens with telemetry_shared (base_in + cr + out + cw = 1150, no rs double-count).
        assert len(recorded_spans) == 1
        assert recorded_spans[0]["total_tokens"] == 1150
        assert recorded_spans[0]["uncached_tokens"] == 350
        assert len(finops_calls) == 1
        assert finops_calls[0][3] == 200  # tokens_in passed to FinOps is normalized base_in
    finally:
        _reset_live_store()


def test_live_telemetry_latest_bucket_index_credits_active_scope_and_evicts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _reset_live_store()
    sid = "sess-reused"
    monkeypatch.setattr(_store, "_bump_live_rev", lambda: 1)
    monkeypatch.setattr(_store, "_publish_telemetry_delta", lambda *_a, **_kw: None)
    monkeypatch.setattr(_store, "_tip_alias_get", lambda s: s)
    monkeypatch.setattr(_store, "_session_coords_get", lambda _s: ("root-b", "scope-b"))

    try:
        # Old scope bucket inserted FIRST, then session reused in new scope/step bucket.
        with _store.LIVE_TELEMETRY_LOCK:
            _store._telemetry_entry("root-a", "scope-a", 1, sid)
            _store._telemetry_entry("root-b", "scope-b", 3, sid)
            # Same-scope step_id=0 touch must NOT downgrade step_id=3 back to 0.
            _store._telemetry_entry("root-b", "scope-b", 0, sid)

        _store._telemetry_bump_tool_call(sid, tool_kind="read_file", count=2)
        _store._telemetry_bump_tool_error(sid)

        assert _store.LIVE_TELEMETRY[("scope-a", 1, sid)]["tool_calls"] == 0
        assert _store.LIVE_TELEMETRY[("scope-a", 1, sid)]["tool_errors"] == 0
        assert _store.LIVE_TELEMETRY[("scope-b", 3, sid)]["tool_calls"] == 2
        assert _store.LIVE_TELEMETRY[("scope-b", 3, sid)]["steps"] == 2
        assert _store.LIVE_TELEMETRY[("scope-b", 3, sid)]["tool_errors"] == 1
        assert _store._resolve_telemetry_target(sid) == ("root-b", "scope-b", 3, sid)

        # Bounded eviction when hitting _TELEMETRY_CAP keeps index bounded & removes evicted key.
        monkeypatch.setattr(_store, "_TELEMETRY_CAP", 2)
        _reset_live_store()
        with _store.LIVE_TELEMETRY_LOCK:
            e1 = _store._telemetry_entry("r", "sc", 1, "s1")
            e1["last_updated_ts"] = 1.0
            e2 = _store._telemetry_entry("r", "sc", 1, "s2")
            e2["last_updated_ts"] = 2.0
            e3 = _store._telemetry_entry("r", "sc", 1, "s3")
            e3["last_updated_ts"] = 3.0
        assert ("sc", 1, "s1") not in _store.LIVE_TELEMETRY
        assert len(_store._SESSION_LATEST_KEY) <= 2
        assert "s1" not in _store._SESSION_LATEST_KEY
        assert _store._SESSION_LATEST_KEY["s3"] == ("sc", 1, "s3")
    finally:
        _reset_live_store()


def test_state_db_session_cost_routes_through_sdk_compat_state_reader(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bus_dir = tmp_path / "swarm-bus"
    bus_dir.mkdir(parents=True)
    bus_db = bus_dir / "swarm_bus.db"
    bus_db.write_text("", encoding="utf-8")
    state_db = tmp_path / "state.db"
    state_db.write_text("", encoding="utf-8")

    # Static check: telemetry_store.py must not call raw sqlite3.connect directly.
    src = Path(_store.__file__).read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr == "connect" and isinstance(node.func.value, ast.Name) and node.func.value.id == "sqlite3":
                raise AssertionError("_hooks/telemetry_store.py must not call raw sqlite3.connect")

    seen_paths: list[Path] = []
    seen_sids: list[tuple[str, ...]] = []

    class _FakeReader:
        def __enter__(self) -> "_FakeReader":
            return self

        def __exit__(self, *_a: Any) -> None:
            pass

        def session_rows(self, sids: Any) -> dict[str, dict[str, Any]]:
            seen_sids.append(tuple(sids))
            return {
                "tip-1": {"estimated_cost_usd": 0.0},
                "canon-1": {"estimated_cost_usd": 1.75},
            }

    fake_sdk = types.SimpleNamespace(
        state_reader=lambda p: (seen_paths.append(Path(p)) or _FakeReader()),
    )
    monkeypatch.setattr(_store._db_conn, "_db_path", lambda: str(bus_db))
    monkeypatch.setattr(_hooks_config, "_sdk_module", lambda: fake_sdk)

    cost = _store._state_db_session_cost(("tip-1", "canon-1"))
    assert cost == pytest.approx(1.75)
    assert seen_paths == [state_db]
    assert seen_sids == [("tip-1", "canon-1")]

    # Missing sdk_compat degrades cleanly to None without raising.
    monkeypatch.setattr(_hooks_config, "_sdk_module", lambda: None)
    assert _store._state_db_session_cost(("tip-1",)) is None


def test_telemetry_shared_merges_reported_or_estimated_cost_when_cost_usd_zero() -> None:
    target = _ts._new_tele_entry("s1")
    _ts._merge_live_entry_into(
        target,
        {
            "input_tokens": 200,
            "cache_read_tokens": 800,
            "output_tokens": 150,
            "cost_usd": 0.0,
            "estimated_api_equiv_usd": 0.1234,
        },
    )
    assert target["cost"] == pytest.approx(0.1234)
    assert target["cost_usd"] == pytest.approx(0.1234)
    assert target["proc"] == 1150
    assert target["cache_hit_pct"] == pytest.approx(80.0)


def test_lineage_catalog_sync_never_falls_back_to_audit_chain_cost(tmp_path: Path) -> None:
    assert not hasattr(_lineage, "_audit_cost"), "EL-25: dead _audit_cost helper must be removed"

    db_path = tmp_path / "swarm_bus.db"
    conn = _bus.connect(str(db_path))
    try:
        sid = "sw-cat-cost"
        _bus.scope_open(
            conn,
            root_swarm_id=sid,
            owner_session="sess_owner",
            vision_anchor={"goal": "Verify catalog cost SSOT"},
            loop_spec={"project_root": str(tmp_path)},
        )
        # Insert a misleading audit_chain cost that MUST NOT leak into swarm_catalog.
        conn.execute(
            "INSERT INTO audit_chain"
            " (ts, scope_id, epoch_num, actor_session, role, event_type, tool_name,"
            "  args_sha256, decision, reason, cost_usd, prev_hash, entry_hash)"
            " VALUES (1.0, ?, 1, 'sess_owner', 'primary', 'test', 'tool', 'sha', 'allow', '', 99.99, '', 'h1')",
            (sid,),
        )
        conn.commit()

        row = _lineage.catalog_sync_scope(conn, sid, base_db_path=db_path)
        assert row is not None
        assert row["cost_usd"] == pytest.approx(0.0)

        # When close_capsule_json carries canonical cost, catalog reflects capsule strictly.
        cap = json.dumps({"totals": {"cost_usd": 1.23, "total_tokens": 4567}})
        conn.execute("UPDATE scopes SET close_capsule_json=? WHERE scope_id=?", (cap, sid))
        conn.commit()
        row2 = _lineage.catalog_sync_scope(conn, sid, base_db_path=db_path)
        assert row2 is not None
        assert row2["cost_usd"] == pytest.approx(1.23)
        assert row2["total_tokens"] == 4567
    finally:
        conn.close()
        _bus.close_pooled(str(db_path))
