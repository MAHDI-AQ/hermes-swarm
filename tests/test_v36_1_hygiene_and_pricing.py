"""v0.36.1 Lane C — Turn-1 Hygiene, Schemas, Honest Pricing & Test Alignment."""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path
from typing import Any

import pytest

import bus
import schemas
from _board import steps_overview, telemetry_shared
from _hooks import telemetry_budget, telemetry_store
from _runner.packets import primary as primary_pkt


def _reset_live_store() -> None:
    with telemetry_store.LIVE_TELEMETRY_LOCK:
        telemetry_store.LIVE_TELEMETRY.clear()
        idx = getattr(telemetry_store, "_SESSION_LATEST_KEY", None)
        if idx is not None:
            idx.clear()


# ── 1. Bug #6A: Zero literal @file / @file: in Primary prompts ───────────────


def test_primary_prompts_contain_zero_literal_at_file_markers() -> None:
    samples = {
        "primary_turn1(composer=False)": primary_pkt.primary_turn1_launch_instructions(composer_paste=False),
        "primary_turn1(composer=True)": primary_pkt.primary_turn1_launch_instructions(composer_paste=True),
        "guidance()": primary_pkt.guidance(),
    }
    for label, text in samples.items():
        assert "@file:" not in text, f"{label} still contains literal '@file:'"
        assert "@file" not in text, f"{label} still contains literal '@file'"
        assert "pin_sources" in text, f"{label} must still mention pin_sources"


# ── 2. Bug #6B + #7A: Schema clarity & strict budget invariants ──────────────


def test_schema_launch_micro_and_grant_paths_within_budgets() -> None:
    scope_desc = schemas.HIVE_SCOPE["description"]
    assert scope_desc.startswith("Launch/control") or "action='launch'" in scope_desc[:120], scope_desc
    assert "action='launch'" in scope_desc
    assert "goal" in scope_desc and "pin_sources" in scope_desc and "steps" in scope_desc

    micro_props = schemas.MICRO_SCOPE["parameters"]["properties"]
    assert "steps" in micro_props, "MICRO_SCOPE must declare steps"
    assert "pin_sources" in micro_props, "MICRO_SCOPE must declare pin_sources"

    gp_prop = schemas.HIVE_POST["parameters"]["properties"]["grant_paths"]
    gp_desc = str(gp_prop.get("description") or "")
    assert "steer" in gp_desc.lower(), f"grant_paths missing kind='steer' precondition: {gp_desc!r}"
    assert "single" in gp_desc.lower() or "one" in gp_desc.lower() or "1 live" in gp_desc.lower(), gp_desc
    assert "decision" in gp_desc.lower() or "resolves" in gp_desc.lower(), gp_desc

    # Hard invariants (Tightening #4)
    assert len(schemas.ALL_SCHEMAS) == 9
    scope_actions = schemas.HIVE_SCOPE["parameters"]["properties"]["action"]["enum"]
    assert len(scope_actions) == 36
    for required_action in ("step_control", "member_control", "launch"):
        assert required_action in scope_actions
    assert "pin_sources" in schemas.HIVE_SCOPE["parameters"]["properties"]
    assert "reason" in schemas.HIVE_SCOPE["parameters"]["properties"]

    all_chars = len(json.dumps(schemas.ALL_SCHEMAS))
    assert all_chars <= 14_000, f"ALL_SCHEMAS={all_chars} > 14000"
    assert schemas.MICRO_SCHEMA_MAX_TOKENS <= 800
    for seat, names in schemas.SEAT_MICRO_SCHEMAS.items():
        toks = schemas.estimate_schema_tokens([schemas.MICRO_SCHEMAS[n] for n in names])
        assert toks <= schemas.MICRO_SCHEMA_MAX_TOKENS, f"{seat}={toks} > {schemas.MICRO_SCHEMA_MAX_TOKENS}"


# ── 3. Bug #7B: Honest pricing fallback with cost_status="estimated" ─────────


def test_compute_cost_breakdown_zero_reported_falls_back_to_estimated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        telemetry_budget,
        "price_usage_via_host",
        lambda *_a, **_kw: {"ok": True, "cost_usd": 0.0425, "status": "estimated", "source": "catalog", "label": "est"},
    )

    # Zero reported cost + positive estimate -> fallback basis is api_equiv_estimated, status is "estimated"
    bd_zero = telemetry_budget.compute_cost_breakdown(
        {"input_tokens": 1000, "output_tokens": 200, "cost_usd": 0.0},
        model="fake-model",
        provider="custom",
    )
    assert bd_zero["reported_cost_usd"] == pytest.approx(0.0)
    assert bd_zero["estimated_api_equiv_usd"] == pytest.approx(0.0425)
    assert bd_zero["cost_basis"] == "api_equiv_estimated"
    assert bd_zero["cost_status"] == "estimated"

    # Positive reported cost -> stays "reported" / "priced", keeping both fields distinct
    bd_pos = telemetry_budget.compute_cost_breakdown(
        {"input_tokens": 1000, "output_tokens": 200, "cost_usd": 0.09},
        model="fake-model",
        provider="custom",
    )
    assert bd_pos["reported_cost_usd"] == pytest.approx(0.09)
    assert bd_pos["estimated_api_equiv_usd"] == pytest.approx(0.0425)
    assert bd_pos["cost_basis"] == "reported"
    assert bd_pos["cost_status"] == "priced"


def test_post_api_request_zero_reported_uses_estimated_cost(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _reset_live_store()
    sid = "sess-v361-est"
    root = "sw-v361-est"
    try:
        monkeypatch.setattr(telemetry_budget._rs, "_is_in_ram_swarm_maps", lambda _s: True)
        monkeypatch.setattr(telemetry_budget._rs, "_resolve_telemetry_target", lambda _s: (root, root, 1, sid))
        monkeypatch.setattr(telemetry_budget._rs, "_bump_live_rev", lambda: 1)
        monkeypatch.setattr(telemetry_budget._rs, "_publish_telemetry_delta", lambda *_a, **_kw: None)
        monkeypatch.setattr(telemetry_budget._rs, "_loop_driver", lambda: None)
        monkeypatch.setattr(telemetry_budget, "_note_post_api_budget", lambda *_a, **_kw: None)
        monkeypatch.setattr(telemetry_budget, "_check_budget_and_record_span", lambda *_a, **_kw: "")
        monkeypatch.setattr(telemetry_budget, "_record_finops_request_usage", lambda *_a, **_kw: None)
        monkeypatch.setattr(
            telemetry_budget,
            "compute_cost_breakdown",
            lambda *_a, **_kw: {
                "reported_cost_usd": 0.0,
                "estimated_api_equiv_usd": 0.0315,
                "cost_basis": "api_equiv_estimated",
                "cost_status": "estimated",
            },
        )
        telemetry_budget._on_post_api_request_inner(
            session_id=sid,
            model="fake-model",
            provider="custom",
            usage={"input_tokens": 500, "output_tokens": 100, "cost_usd": 0.0},
        )
        snap = telemetry_store.get_live_telemetry(root)["sessions"][sid]
        assert snap["cost_usd"] == pytest.approx(0.0315)
        assert snap["reported_cost_usd"] == pytest.approx(0.0)
        assert snap["estimated_api_equiv_usd"] == pytest.approx(0.0315)
        assert snap["cost_basis"] == "api_equiv_estimated"
    finally:
        _reset_live_store()


def test_telemetry_store_compute_api_cost_prefers_positive_over_zero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_pricing = types.SimpleNamespace(
        CanonicalUsage=lambda **kw: types.SimpleNamespace(total_tokens=kw.get("input_tokens", 0) + kw.get("output_tokens", 0), **kw),
        estimate_usage_cost=lambda *_a, **_kw: types.SimpleNamespace(amount_usd=0.0123),
        normalize_usage=lambda u, **_kw: types.SimpleNamespace(total_tokens=0),
    )
    monkeypatch.setitem(sys.modules, "agent.usage_pricing", fake_pricing)
    res = telemetry_store._compute_api_request_cost_usd(
        {"input_tokens": 1000, "output_tokens": 200, "cost_usd": 0.0},
        model="fake-model",
    )
    assert res is not None
    assert res[0] == "delta"
    assert res[1] == pytest.approx(0.0123)


def test_collect_room_telemetry_folds_persisted_forensics_estimated_cost(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_SWARM_DATA_DIR", str(tmp_path / "plugin-data"))
    db = bus.db_path()
    conn = bus.connect(db, pooled=False)
    try:
        sid = "sw-v361-fx"
        bus.scope_open(
            conn,
            root_swarm_id=sid,
            scope_id=sid,
            owner_session="sess-owner",
            tier="B",
            vision_anchor={"goal": "Verify restart-safe forensics pricing"},
            loop_spec={"project_root": str(tmp_path)},
        )
        bus.roster_upsert(conn, sid, "sess-w1", role_name="coder-1", role_profile="coder", state="done")
        # Persist forensics with reported=0.0 and estimated_api_equiv_usd=0.275 (no live telemetry, no state.db)
        bus.runtime_kv_set(
            conn,
            sid,
            "scope_metrics",
            {
                "forensics": {
                    "v": 1,
                    "totals": {
                        "reported_cost_usd": 0.0,
                        "estimated_api_equiv_usd": 0.275,
                    },
                    "by_session": {
                        "sess-w1": {
                            "session_id": "sess-w1",
                            "role": "coder-1",
                            "role_profile": "coder",
                            "counters": {
                                "reported_cost_usd": 0.0,
                                "estimated_api_equiv_usd": 0.275,
                                "tokens_in": 1200,
                                "tokens_out": 300,
                            },
                        }
                    },
                    "by_role": {},
                    "protocol_tools": {},
                    "domain_tools": {},
                }
            },
        )
        res = telemetry_shared.collect_room_telemetry(conn, None, sid, [sid])
        assert res["scope_costs"][sid] == pytest.approx(0.275)
        assert res["by_scope"][sid]["cost_status"] == "estimated"
        assert res["scope_cost_statuses"][sid] == "estimated"

        summary = telemetry_shared._build_cache_efficiency_summary(
            res["token_parts"], session_tele=res["simple_by_session"], scope_ids=[sid]
        )
        assert summary["cost_usd"] == pytest.approx(0.275)
        assert summary["cost_status"] == "estimated"

        bs = steps_overview._build_budget_summary(
            {"scope_id": sid, "budget_json": "{}"},
            cost_usd=summary["cost_usd"],
            token_summary=summary,
        )
        assert bs["cost_status"] == "estimated"
        assert bs["usage"]["cost_status"] == "estimated"
    finally:
        conn.close()
        bus.close_pooled(db)


def test_collect_room_telemetry_reprices_zero_cost_state_db_rows_as_estimated(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _FakeReader:
        def usage_by_session_model(self, _sids: Any) -> dict[str, list[dict[str, Any]]]:
            return {
                "sess-db1": [
                    {
                        "model": "fake-model",
                        "input_tokens": 2000,
                        "output_tokens": 500,
                        "cache_read_tokens": 1000,
                        "cache_write_tokens": 0,
                        "reasoning_tokens": 0,
                        "api_call_count": 2,
                        "estimated_cost_usd": 0.0,
                    }
                ]
            }

        def session_rows(self, _sids: Any) -> dict[str, dict[str, Any]]:
            return {"sess-db1": {"model": "fake-model", "estimated_cost_usd": 0.0}}

        def close(self) -> None:
            pass

    monkeypatch.setattr(telemetry_shared, "_state_reader", lambda _c: (_FakeReader(), False))
    monkeypatch.setattr(
        telemetry_budget,
        "price_usage_via_host",
        lambda *_a, **_kw: {"ok": True, "cost_usd": 0.088, "status": "estimated", "source": "catalog"},
    )

    res = telemetry_shared.collect_room_telemetry(
        None,
        object(),
        "sw-v361-reprice",
        ["sw-v361-reprice"],
        roster_rows=[{"scope_id": "sw-v361-reprice", "child_session": "sess-db1", "tip_session_id": ""}],
    )
    assert res["scope_costs"]["sw-v361-reprice"] == pytest.approx(0.088)
    assert res["by_scope"]["sw-v361-reprice"]["cost_status"] == "estimated"
    assert res["simple_by_session"]["sess-db1"]["cost_status"] == "estimated"
    summary = telemetry_shared._build_cache_efficiency_summary(
        res["token_parts"], session_tele=res["simple_by_session"], scope_ids=["sw-v361-reprice"]
    )
    assert summary["cost_usd"] == pytest.approx(0.088)
    assert summary["cost_status"] == "estimated"


def test_merge_live_entry_distinguishes_reported_vs_estimated_cost_status() -> None:
    est = telemetry_shared._new_tele_entry("s-est")
    telemetry_shared._merge_live_entry_into(
        est,
        {"input_tokens": 100, "output_tokens": 50, "cost_usd": 0.0, "estimated_api_equiv_usd": 0.05},
    )
    assert est["cost_usd"] == pytest.approx(0.05)
    assert est["cost_status"] == "estimated"

    rep = telemetry_shared._new_tele_entry("s-rep")
    telemetry_shared._merge_live_entry_into(
        rep,
        {"input_tokens": 100, "output_tokens": 50, "cost_usd": 0.0, "reported_cost_usd": 0.07, "estimated_api_equiv_usd": 0.05},
    )
    assert rep["cost_usd"] == pytest.approx(0.07)
    assert rep["cost_status"] == "priced"

    unk = telemetry_shared._new_tele_entry("s-unk")
    telemetry_shared._merge_live_entry_into(unk, {"input_tokens": 100, "output_tokens": 50, "cost_usd": 0.0})
    assert unk["cost_usd"] == pytest.approx(0.0)
    assert unk["cost_status"] == "unknown"
