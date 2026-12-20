"""Wave 29.0 — Per-Seat Cost, Token & Latency Forensics Profiler.

What is pinned here:

* exact per-seat / per-role token and tool rollups persisted in the additive
  ``runtime_kv`` ``scope_metrics.forensics`` blob (schema stays 12) and close capsules;
* ``domain_tool_calls`` vs. ``protocol_tool_calls`` (itemized ``hive_*`` names) and
  ``protocol_rejections_count`` separation;
* ``resumption_idle_gap_s`` timing from roster finish timestamps;
* ``orchestration_overhead_ratio = (orchestrator_seat_tokens + protocol_turn_tokens) /
  max(1, total_scope_tokens)``;
* deterministic ``estimated_api_equiv_usd`` via ``agent.usage_pricing.CostResult`` with
  input / cache write / cache read / output / reasoning priced distinctly and never
  conflated with provider-``reported_cost_usd``;
* post-tool hook attribution and ``/swarm telemetry [scope_id]`` rendering.
"""

from __future__ import annotations

import json
import sys
import types
from types import SimpleNamespace

import pytest

from _kit import load

bus = load("bus")
tools = load("tools")
init = load("__init__")
telemetry_budget = load("_hooks.telemetry_budget")
commands = load("commands")

SID = "sw-v29-00"


@pytest.fixture()
def clean_env(tmp_path, monkeypatch):
    home = tmp_path / "hermes-home"
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    conn = bus.connect(db)
    bus.reset_finops_state_for_tests()
    yield SimpleNamespace(tmp=tmp_path, conn=conn, db=db, home=home)
    try:
        bus.close_lineage_writer()
        bus.close_pooled(db)
    except Exception:
        pass


def _open_scope(conn, sid: str = SID, owner: str = "sess-owner") -> str:
    bus.scope_open(
        conn,
        scope_id=sid,
        root_swarm_id=sid,
        owner_session=owner,
        tier="B",
        vision_anchor={"goal": "wave 29.0 forensics"},
        loop_spec={},
    )
    return sid


def _member(conn, sid: str, session: str, name: str, profile: str) -> None:
    bus.roster_upsert(conn, sid, session, role_name=name, role_profile=profile, parent_session="sess-owner")


# ── exact per-seat rollups, domain vs protocol, overhead ratio ────────────────


def test_exact_per_seat_token_tool_rollups_and_overhead_ratio(clean_env):
    conn = clean_env.conn
    sid = _open_scope(conn)
    _member(conn, sid, "sess-owner", "coordinator", "coordinator")
    _member(conn, sid, "coder_1", "coder-1", "coder")
    _member(conn, sid, "ver_1", "verifier-1", "verifier")

    # coordinator seat (orchestrator): 1800 total tokens
    bus.finops_record_usage(
        conn, sid, "sess-owner",
        tokens_in=1000, tokens_out=200, cache_read=500, cache_write=100, reasoning_tokens=50,
        wall_active_s=2.5, reported_cost_usd=0.12, estimated_api_equiv_usd=0.15,
        role="coordinator", role_profile="coordinator",
    )
    # builder normal domain turn: 3600 total tokens
    bus.finops_record_usage(
        conn, sid, "coder_1",
        tokens_in=2000, tokens_out=400, cache_read=1000, cache_write=200, reasoning_tokens=80,
        wall_active_s=5.0, estimated_api_equiv_usd=0.30,
        role="coder-1", role_profile="coder", protocol_only_turn=False,
    )
    # builder protocol-only turn: 120 tokens counted as protocol_turn_tokens
    bus.finops_record_usage(
        conn, sid, "coder_1",
        tokens_in=100, tokens_out=20, reasoning_tokens=0,
        estimated_api_equiv_usd=0.01,
        role="coder-1", role_profile="coder", protocol_only_turn=True,
    )
    # verifier: 360 total tokens
    bus.finops_record_usage(
        conn, sid, "ver_1",
        tokens_in=300, tokens_out=60, estimated_api_equiv_usd=0.05,
        role="verifier-1", role_profile="verifier", protocol_only_turn=False,
    )

    # domain vs protocol tool separation + itemization + rejection count
    bus.finops_record_tool_call(conn, sid, "sess-owner", "hive_spawn", role="coordinator", role_profile="coordinator")
    bus.finops_record_tool_call(conn, sid, "sess-owner", "hive_post", role="coordinator", role_profile="coordinator")
    bus.finops_record_tool_call(conn, sid, "coder_1", "read_file", role="coder-1", role_profile="coder")
    bus.finops_record_tool_call(conn, sid, "coder_1", "patch", role="coder-1", role_profile="coder")
    bus.finops_record_tool_call(conn, sid, "coder_1", "hive_submit", role="coder-1", role_profile="coder")
    bus.finops_record_tool_call(
        conn, sid, "coder_1", "hive_inbox", role="coder-1", role_profile="coder", rejected=True
    )
    bus.finops_record_tool_call(conn, sid, "ver_1", "read_file", role="verifier-1", role_profile="verifier")
    bus.finops_record_tool_call(conn, sid, "ver_1", "hive_submit", role="verifier-1", role_profile="verifier")

    report = bus.finops_scope_report(conn, sid)
    t = report["totals"]
    assert report["found"] is True
    assert (t["tokens_in"], t["tokens_out"], t["cache_read"], t["cache_write"], t["reasoning_tokens"]) == (
        3400, 680, 1500, 300, 130
    )
    assert t["total_tokens"] == 3400 + 680 + 1500 + 300 == 5880
    assert t["domain_tool_calls"] == 3
    assert t["protocol_tool_calls"] == 5
    assert t["protocol_rejections_count"] == 1
    assert report["protocol_tools"] == {
        "hive_spawn": 1, "hive_post": 1, "hive_submit": 2, "hive_inbox": 1
    }
    assert report["domain_tools"] == {"read_file": 2, "patch": 1}
    assert t["wall_active_s"] == pytest.approx(7.5)
    assert t["reported_cost_usd"] == pytest.approx(0.12)
    assert t["estimated_api_equiv_usd"] == pytest.approx(0.51)

    # overhead = (coordinator 1800 + coder protocol-only turn 120) / max(1, 5880)
    assert t["orchestrator_seat_tokens"] == 1800
    assert t["protocol_turn_tokens"] == 120
    assert t["orchestration_overhead_ratio"] == pytest.approx(round(1920 / 5880, 6))

    # per-seat rollups
    seats = report["by_session"]
    assert seats["coder_1"]["total_tokens"] == 3720
    assert seats["coder_1"]["domain_tool_calls"] == 2
    assert seats["coder_1"]["protocol_tool_calls"] == 2
    assert seats["coder_1"]["protocol_rejections_count"] == 1
    assert seats["coder_1"]["protocol_tools"] == {"hive_submit": 1, "hive_inbox": 1}
    assert seats["coder_1"]["domain_tools"] == {"read_file": 1, "patch": 1}
    assert seats["sess-owner"]["is_orchestrator"] is True
    assert seats["sess-owner"]["total_tokens"] == 1800
    assert seats["ver_1"]["total_tokens"] == 360

    # per-role rollups
    roles = report["by_role"]
    assert roles["coordinator"]["total_tokens"] == 1800
    assert roles["coder"]["total_tokens"] == 3720
    assert roles["coder"]["protocol_tool_calls"] == 2
    assert roles["verifier"]["total_tokens"] == 360

    # additive storage in scope_metrics (existing keys intact)
    metrics = bus.scope_metrics(conn, sid, derive=False)
    assert metrics["forensics"]["totals"]["total_tokens"] == 5880
    assert set(bus.SCOPE_METRIC_KEYS) <= set(metrics.keys())


def test_auto_protocol_only_turn_tracker_attributes_protocol_tokens(clean_env):
    conn = clean_env.conn
    sid = _open_scope(conn, "sw-v29-00-auto")
    _member(conn, sid, "coder_1", "coder-1", "coder")
    bus.finops_clear_turn_tools(sid, "coder_1")
    bus.finops_note_turn_tool(sid, "coder_1", "hive_inbox")
    bus.finops_note_turn_tool(sid, "coder_1", "hive_submit")
    res = bus.finops_record_usage(
        conn, sid, "coder_1",
        tokens_in=400, tokens_out=100, role="coder-1", role_profile="coder",
    )
    assert res["report"]["totals"]["protocol_turn_tokens"] == 500
    # EL-06: zero domain work yet -> overhead ratio is None (never bogus 100%).
    assert res["report"]["totals"]["orchestration_overhead_ratio"] is None

    # A mixed turn is NOT protocol-only.
    bus.finops_clear_turn_tools(sid, "coder_1")
    bus.finops_note_turn_tool(sid, "coder_1", "hive_post")
    bus.finops_note_turn_tool(sid, "coder_1", "read_file")
    res2 = bus.finops_record_usage(
        conn, sid, "coder_1",
        tokens_in=100, tokens_out=20, role="coder-1", role_profile="coder",
    )
    assert res2["report"]["totals"]["protocol_turn_tokens"] == 500
    assert res2["report"]["totals"]["total_tokens"] == 620


# ── resumption idle gap timing ────────────────────────────────────────────────


def test_resumption_idle_gap_timing_from_roster_finish_timestamps(clean_env):
    conn = clean_env.conn
    sid = _open_scope(conn, "sw-v29-00-gap")
    _member(conn, sid, "coder_1", "coder-1", "coder")
    _member(conn, sid, "ver_1", "verifier-1", "verifier")
    conn.execute(
        "UPDATE roster SET last_turn_end_ts=?, stopped_ts=NULL WHERE scope_id=? AND child_session=?",
        (1000.0, sid, "coder_1"),
    )
    conn.execute(
        "UPDATE roster SET last_turn_end_ts=?, stopped_ts=NULL WHERE scope_id=? AND child_session=?",
        (1005.0, sid, "ver_1"),
    )
    conn.commit()

    assert bus.finops_compute_resumption_idle_gap(conn, sid, now=1012.5) == pytest.approx(7.5)
    assert bus.finops_compute_resumption_idle_gap(conn, sid, now=1012.5, exclude_session="ver_1") == pytest.approx(12.5)
    assert bus.finops_compute_resumption_idle_gap(conn, sid, now=990.0) == 0.0

    res = bus.finops_record_wake_idle_gap(
        conn, sid, "coder_1", role="coder-1", role_profile="coder", now=1012.5
    )
    assert res["ok"] is True
    assert res["report"]["totals"]["resumption_idle_gap_s"] == pytest.approx(7.5)
    assert res["report"]["by_session"]["coder_1"]["resumption_idle_gap_s"] == pytest.approx(7.5)
    assert res["report"]["by_role"]["coder"]["resumption_idle_gap_s"] == pytest.approx(7.5)

    # A second wake 7.5s later accumulates gap deterministically.
    res2 = bus.finops_record_wake_idle_gap(
        conn, sid, "ver_1", role="verifier-1", role_profile="verifier", now=1020.0
    )
    assert res2["report"]["totals"]["resumption_idle_gap_s"] == pytest.approx(15.0 + 7.5)


# ── CostResult pricing accuracy + reported/estimated separation ───────────────


def _fake_pricing_module(calls: list[dict]) -> types.ModuleType:
    rates = {
        "input_tokens": 2.0,
        "output_tokens": 10.0,
        "cache_read_tokens": 0.5,
        "cache_write_tokens": 2.5,
        "reasoning_tokens": 7.0,
    }

    class _CanonicalUsage:
        def __init__(self, **kw):
            self.__dict__.update(kw)

    class _CostResult:
        def __init__(self, amount):
            self.amount_usd = amount
            self.status = "estimated"
            self.source = "table"
            self.label = f"~${amount:.4f}"

    def _estimate(model_name, usage, *, provider=None, base_url=None, api_key=None):
        fields = {
            k: int(getattr(usage, k, 0) or 0)
            for k in rates
        }
        calls.append({"model": model_name, "provider": provider, "fields": fields})
        amount = sum(fields[k] * rates[k] for k in rates) / 1_000_000.0
        return _CostResult(amount)

    mod = types.ModuleType("agent.usage_pricing")
    mod.CostResult = _CostResult
    mod.CanonicalUsage = _CanonicalUsage
    mod.estimate_usage_cost = _estimate
    mod.normalize_usage = lambda *_a, **_k: _CanonicalUsage()
    return mod


def test_cost_result_estimated_api_equiv_and_reported_never_conflated(monkeypatch):
    calls: list[dict] = []
    pricing_mod = _fake_pricing_module(calls)
    monkeypatch.setitem(sys.modules, "agent.usage_pricing", pricing_mod)
    monkeypatch.setitem(sys.modules, "agent.aux_accounting", None)

    usage = {
        "input_tokens": 1_000_000,
        "output_tokens": 200_000,
        "cache_read_tokens": 4_000_000,
        "cache_write_tokens": 500_000,
        "reasoning_tokens": 100_000,
    }
    expected = (1_000_000 * 2.0 + 200_000 * 10.0 + 4_000_000 * 0.5 + 500_000 * 2.5 + 100_000 * 7.0) / 1_000_000.0
    assert expected == pytest.approx(7.95)

    bd = telemetry_budget.compute_cost_breakdown(usage, model="fake-model", provider="custom")
    assert bd["ok"] is True
    assert bd["reported_cost_usd"] is None
    assert bd["estimated_api_equiv_usd"] == pytest.approx(7.95)
    assert bd["cost_basis"] == "api_equiv_estimated"
    assert bd["usage_priced"] == {
        "input_tokens": 1_000_000,
        "output_tokens": 200_000,
        "cache_read_tokens": 4_000_000,
        "cache_write_tokens": 500_000,
        "reasoning_tokens": 100_000,
    }
    assert calls and calls[-1]["fields"] == bd["usage_priced"]

    # Provider-reported cost is carried separately; the API-equivalent is still computed.
    bd2 = telemetry_budget.compute_cost_breakdown(
        {**usage, "cost_usd": 11.25}, model="fake-model", provider="custom"
    )
    assert bd2["reported_cost_usd"] == pytest.approx(11.25)
    assert bd2["estimated_api_equiv_usd"] == pytest.approx(7.95)
    assert bd2["cost_basis"] == "reported"
    assert bd2["reported_cost_usd"] != bd2["estimated_api_equiv_usd"]

    # Safe fallback: pricing unavailable -> estimate None, reported still preserved, never raises.
    monkeypatch.setitem(sys.modules, "agent.usage_pricing", None)
    bd3 = telemetry_budget.compute_cost_breakdown(usage, model="fake-model", provider="custom")
    assert bd3["estimated_api_equiv_usd"] is None
    assert bd3["reported_cost_usd"] is None
    assert bd3["cost_basis"] == "unavailable"
    bd4 = telemetry_budget.compute_cost_breakdown(
        {**usage, "estimated_cost_usd": 3.5}, model="fake-model", provider="custom"
    )
    assert bd4["reported_cost_usd"] == pytest.approx(3.5)
    assert bd4["estimated_api_equiv_usd"] is None
    assert bd4["cost_basis"] == "reported"


# ── hook integration, close capsule, merge, command surface ───────────────────


def test_post_tool_hook_attributes_domain_protocol_and_rejections(clean_env):
    conn = clean_env.conn
    sid = _open_scope(conn, "sw-v29-00-hook", owner="owner_1")
    _member(conn, sid, "owner_1", "coordinator", "coordinator")
    _member(conn, sid, "coder_1", "coder-1", "coder")
    bus.reset_finops_state_for_tests()

    init._on_post_tool_call(
        tool_name="read_file", args={"path": "src/a.py"}, result="body",
        session_id="coder_1", tool_call_id="tc-r1", status="ok",
    )
    init._on_post_tool_call(
        tool_name="patch", args={"path": "src/a.py", "old_string": "a", "new_string": "b"}, result="ok",
        session_id="coder_1", tool_call_id="tc-p1", status="ok",
    )
    init._on_post_tool_call(
        tool_name="hive_submit", args={"outcome": "done", "summary": "done"},
        result={"ok": False, "error": "run verification first"},
        session_id="coder_1", tool_call_id="tc-s1", status="ok",
    )
    init._on_post_tool_call(
        tool_name="hive_post", args={"to": "coordinator", "body": "done"},
        result={"ok": True}, session_id="coder_1", tool_call_id="tc-h1", status="ok",
    )

    report = bus.finops_scope_report(conn, sid)
    t = report["totals"]
    assert t["domain_tool_calls"] == 2
    assert t["protocol_tool_calls"] == 2
    assert t["protocol_rejections_count"] == 1
    assert report["domain_tools"] == {"read_file": 1, "patch": 1}
    assert report["protocol_tools"] == {"hive_submit": 1, "hive_post": 1}
    assert report["by_session"]["coder_1"]["role_profile"] == "coder"


def test_close_capsule_and_scope_metrics_carry_forensics(clean_env):
    conn = clean_env.conn
    sid = _open_scope(conn, "sw-v29-00-cap")
    _member(conn, sid, "coder_1", "coder-1", "coder")
    bus.finops_record_usage(
        conn, sid, "coder_1",
        tokens_in=800, tokens_out=200, cache_read=100, cache_write=50, reasoning_tokens=25,
        wall_active_s=4.0, reported_cost_usd=0.2, estimated_api_equiv_usd=0.25,
        role="coder-1", role_profile="coder",
    )
    bus.finops_record_tool_call(conn, sid, "coder_1", "read_file", role="coder-1", role_profile="coder")
    bus.finops_record_tool_call(conn, sid, "coder_1", "hive_submit", role="coder-1", role_profile="coder")
    bus.finops_record_resumption_idle_gap(
        conn, sid, idle_gap_s=3.25, session_id="coder_1", role="coder-1", role_profile="coder"
    )
    closed = bus.scope_close(conn, sid, summary="forensic close", closed_by="sess-owner")
    assert closed["ok"] is True

    capsule = bus.scope_close_capsule(conn, sid)
    assert capsule["forensics"]["totals"]["tokens_in"] == 800
    assert capsule["forensics"]["totals"]["total_tokens"] == 1150
    assert capsule["forensics"]["by_session"]["coder_1"]["domain_tool_calls"] == 1
    assert capsule["totals"]["reported_cost_usd"] == pytest.approx(0.2)
    assert capsule["totals"]["estimated_api_equiv_usd"] == pytest.approx(0.25)
    assert capsule["totals"]["protocol_tool_calls"] == 1
    assert capsule["totals"]["resumption_idle_gap_s"] == pytest.approx(3.25)
    member = next(m for m in capsule["members"] if m["session"] == "coder_1")
    assert member["forensics"]["total_tokens"] == 1150


def test_merge_reports_for_room_recomputes_overhead_ratio(clean_env):
    conn = clean_env.conn
    sid_a = _open_scope(conn, "sw-v29-00-ma")
    sid_b = _open_scope(conn, "sw-v29-00-mb")
    bus.finops_record_usage(
        conn, sid_a, "coord", tokens_in=500, tokens_out=100,
        role="coordinator", role_profile="coordinator",
    )
    bus.finops_record_usage(
        conn, sid_b, "coder", tokens_in=400, tokens_out=100,
        role="coder-1", role_profile="coder",
    )
    rep_a = bus.finops_scope_report(conn, sid_a)
    rep_b = bus.finops_scope_report(conn, sid_b)
    merged = bus.finops_merge_reports([rep_a, rep_b])
    assert merged["totals"]["total_tokens"] == 1100
    assert merged["totals"]["orchestrator_seat_tokens"] == 600
    assert merged["totals"]["orchestration_overhead_ratio"] == pytest.approx(round(600 / 1100, 6))
    assert set(merged["by_scope"]) == {sid_a, sid_b}
    assert len(merged["seats"]) == 2


def test_command_telemetry_parses_and_renders_forensics(clean_env, monkeypatch):
    conn = clean_env.conn
    sid = _open_scope(conn, SID)
    _member(conn, sid, "coder_1", "coder-1", "coder")
    bus.finops_record_usage(
        conn, sid, "coder_1",
        tokens_in=1000, tokens_out=200, cache_read=100, cache_write=50, reasoning_tokens=25,
        wall_active_s=1.5, reported_cost_usd=0.1, estimated_api_equiv_usd=0.2,
        role="coder-1", role_profile="coder",
    )
    bus.finops_record_tool_call(conn, sid, "coder_1", "read_file", role="coder-1", role_profile="coder")
    bus.finops_record_tool_call(conn, sid, "coder_1", "hive_submit", role="coder-1", role_profile="coder")
    bus.finops_record_resumption_idle_gap(
        conn, sid, idle_gap_s=2.5, session_id="coder_1", role="coder-1", role_profile="coder"
    )

    assert commands._telemetry_rest("telemetry") == ""
    assert commands._telemetry_rest("telemetry #sw-v29-00") == "#sw-v29-00"
    assert commands._telemetry_rest("telemetry sw-v29-00") == "sw-v29-00"
    assert commands._telemetry_rest("telemetry build a pipeline") is None
    assert commands._telemetry_rest("telemetryx") is None

    monkeypatch.setattr(commands, "_reversibility_conn", lambda session, ref="": (conn, False, sid, ""))
    monkeypatch.setattr(commands._rs, "_close_conn", lambda *a, **k: None)
    text = commands._telemetry_text(None, "sess-owner", "")
    assert "FinOps forensics" in text
    assert "domain 1 · protocol 1" in text
    assert "overhead" in text
    assert "reported $0.1000" in text
    assert "api-equiv estimate $0.2000" in text
    assert "resumption idle 2.50s" in text
    assert "@coder-1" in text

    as_json = commands._telemetry_text(None, "sess-owner", "sw-v29-00 --json")
    parsed = json.loads(as_json)
    assert parsed["scope_id"] == sid
    assert parsed["totals"]["total_tokens"] == 1350
    assert parsed["protocol_tools"] == {"hive_submit": 1}
