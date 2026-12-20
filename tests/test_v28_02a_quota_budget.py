"""Wave 28.2A — quota bridge, route fallback, paused_quota_timer wake and the 15% budget reserve.

Hermetic tests only: a throwaway ``HERMES_HOME`` + ``quota_cache.json``, a temp SQLite bus,
and a fake ``agent.account_usage`` module. Zero LLM calls, zero network.

| behaviour | test |
|---|---|
| ``< 1 ms`` cached headroom reader + host ``read_only=True`` fallback | ``test_headroom_cache_and_readonly_fallback`` |
| ``>= 90%`` headroom steps a high-fanout spawn down to a healthier route | ``test_90_percent_headroom_steps_down_to_healthier_route`` |
| HTTP 429: credential pool rotation before parking | ``test_429_rotates_credential_before_parking`` |
| all routes exhausted + ``reset_at`` → ``paused_quota_timer`` + watchdog wake at ``reset_at + 60s`` | ``test_all_routes_exhausted_parks_and_watchdog_wakes_at_reset_plus_60`` |
| 429 hook wires the same park path | ``test_api_request_error_hook_parks_and_downshifts_routes`` |
| 15% close reserve: builders stop at 85%, verifier/synthesizer land the work at the cap | ``test_15_percent_reserve_landing_at_cap`` |
| 75% helper downshift + effort clamp / 85% wrap-up directive | ``test_budget_hook_persists_phases_and_downshifts_route`` |
| ``0 = unlimited`` token and cost ceilings | ``test_zero_means_unlimited`` |
| public ``agent.usage_pricing`` cost result | ``test_price_usage_via_host_uses_cost_result`` |
"""

from __future__ import annotations

import json
import sys
import time
import types
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from _kit import load

init = load("__init__")
bus = load("bus")
tools = load("tools")
rs = load("runtime_state")
loop_driver = load("loop_driver")
watchdog = load("watchdog")
retention = load("_watchdog.retention")
qb = load("_host.quota_bridge")
tab = load("_hooks.telemetry_budget")
bridge = load("_runner.hermes_bridge")

SESSIONS = ("v282a_pri", "v282a_worker", "v282a_verifier")


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).isoformat()


def _write_quota_cache(home: Path, providers: dict, *, fetched_at: float | None = None) -> Path:
    path = home / "quota_cache.json"
    path.write_text(
        json.dumps({"fetched_at": _iso(fetched_at if fetched_at is not None else time.time()), "providers": providers}),
        encoding="utf-8",
    )
    return path


def _win(label: str, used: float, reset_at: float | None = None, *, scope: str = "account") -> dict:
    return {"label": label, "used_percent": used, "reset_at": _iso(reset_at) if reset_at else None, "scope": scope}


class _Ctx:
    """Minimal PluginContext stand-in with config, hooks and plugin probes."""

    def __init__(self, cwd: Path | None = None) -> None:
        self._cwd = str(cwd or "")
        self.tools: list[dict] = []
        self.hooks: dict[str, object] = {}
        self.commands: dict[str, dict] = {}
        self.skills: dict[str, object] = {}
        self.prompt_sections: dict[str, object] = {}
        self.injected: list[tuple[str, str]] = []
        self.config: dict[str, object] = {}
        self.plugins: set[str] = set()
        self._seq = 0

    def has_plugin(self, plugin_id: str) -> bool:
        return plugin_id in self.plugins

    def session_cwd(self) -> str:
        return self._cwd

    def get_config(self, key: str, default=None):
        return self.config.get(key, default)

    def register_tool(self, *, name, toolset="", schema=None, handler=None, **_kw):
        self.tools.append({"name": name, "toolset": toolset, "schema": schema, "handler": handler})

    def register_hook(self, name, fn):
        self.hooks[name] = fn

    def register_command(self, name, fn, **kwargs):
        self.commands[name] = {"fn": fn, **kwargs}

    def register_skill(self, name, path):
        self.skills[name] = path

    def register_system_prompt_section(self, name, fn, **kwargs):
        self.prompt_sections[name] = fn

    def register_delegation_provider(self, provider):
        return None

    def on_unload(self, fn):
        return None

    def inject_message(self, content, *, session_key="", **_kw):
        self.injected.append((session_key, content))
        return True

    def dispatch_tool(self, name, args=None, *, session_id=""):
        self._seq += 1
        return json.dumps({"ok": True, "subagent_id": f"sa-v282a-{self._seq}"})


@pytest.fixture()
def quota_home(tmp_path, monkeypatch):
    home = tmp_path / "hermes_home"
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    qb.reset_for_tests()
    tab.reset_budget_state_for_tests()
    yield home
    qb.reset_for_tests()
    tab.reset_budget_state_for_tests()


@pytest.fixture()
def env(tmp_path, monkeypatch):
    home = tmp_path / "hermes_home"
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("HERMES_SWARM_DB", raising=False)
    monkeypatch.delenv("HERMES_SWARM_BUS_DB", raising=False)
    monkeypatch.delenv("HERMES_SWARM_MAX_TOKENS", raising=False)
    db = bus.db_path()
    monkeypatch.setenv("HERMES_SWARM_DB_PATH", str(db))
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    monkeypatch.setattr(init, "_db_path", lambda: db)
    qb.reset_for_tests()
    tab.reset_budget_state_for_tests()
    rs.clear_scope_usage_buffer()
    loop_driver.reset_runtime_for_start()
    watchdog.reset_state_for_tests()
    retention._reset_branch_gc_throttle()
    ws = tmp_path / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    ctx = _Ctx(cwd=ws)
    init.register(ctx)
    tools.set_ctx(ctx)
    watchdog.set_plugin_ctx(ctx)
    for sess in SESSIONS:
        init.mark_swarm_opt_in(sess)
    conn = bus.connect(db)
    wakes: list[tuple] = []

    def _wake(*_a, **_kw):
        wakes.append((_a, _kw))
        return {"ok": True, "woke": True}

    monkeypatch.setattr(loop_driver, "wake_teammate", _wake)
    monkeypatch.setattr(loop_driver, "notify_owner_or_wake", _wake)
    monkeypatch.setattr(loop_driver, "replay_pending_wakes", lambda *_a, **_kw: [])
    try:
        yield {"db": db, "conn": conn, "ctx": ctx, "ws": ws, "tmp": tmp_path, "home": home, "wakes": wakes}
    finally:
        bus.set_limits(spawn_depth=0)
        watchdog.stop(timeout_s=1.0)
        watchdog.reset_state_for_tests()
        loop_driver.shutdown_runtime()
        loop_driver.reset_runtime_for_start()
        tools.set_ctx(None)
        watchdog.set_plugin_ctx(None)
        init._PLUGIN_CTX = None  # noqa: SLF001
        rs.clear_scope_usage_buffer()
        qb.reset_for_tests()
        tab.reset_budget_state_for_tests()
        bus.close_pooled(db)


def _open_scope(conn, scope_id: str, owner: str = "v282a_pri") -> None:
    bus.scope_open(
        conn,
        root_swarm_id=scope_id,
        scope_id=scope_id,
        owner_session=owner,
        vision_anchor="wave 28.2a quota budget",
        loop_spec={"opt_in": True},
    )


def _add_member(conn, scope_id: str, session: str, *, role: str = "coder", provider: str = "acme-llm",
                model: str = "acme-1") -> None:
    bus.roster_upsert(
        conn,
        scope_id,
        session,
        role_name=session,
        role_profile=role,
        parent_session="v282a_pri",
        model=model,
        provider=provider,
        state="active",
    )


# ── headroom reader ──────────────────────────────────────────────────────────
def test_headroom_cache_and_readonly_fallback(quota_home, monkeypatch):
    now = time.time()
    _write_quota_cache(
        quota_home,
        {
            "anthropic": {
                "label": "anthropic",
                "unavailable_reason": None,
                "windows": [
                    _win("Session", 42.0, now + 300),
                    _win("Weekly", 96.0, now + 3600),
                ],
            },
            "openai-codex": {
                "label": "openai-codex",
                "unavailable_reason": None,
                "windows": [],
                "accounts": [
                    {"label": "work", "account_label": "work", "windows": [_win("Session", 30.0, now + 300)]},
                    {"label": "personal", "account_label": "personal", "windows": [_win("Session", 93.5, now + 120)]},
                ],
            },
        },
        fetched_at=now,
    )

    # Warm the parsed cache, then measure the cached read path.
    info = qb.read_provider_headroom("anthropic", now=now, allow_host=False)
    assert info["source"] == "cache"
    assert info["available"] is True
    assert info["used_percent"] == pytest.approx(96.0)
    assert info["exhausted"] is True
    assert info["reset_at"] == pytest.approx(now + 3600, abs=1.0)
    assert info["reset_at_iso"] == ""  # ISO is normalized to epoch seconds
    samples = []
    for _ in range(40):
        t0 = time.perf_counter()
        info2 = qb.read_provider_headroom("anthropic", now=now, allow_host=False)
        samples.append((time.perf_counter() - t0) * 1000.0)
        assert info2["used_percent"] == pytest.approx(96.0)
    samples.sort()
    assert samples[len(samples) // 2] < 1.0, f"cached headroom read must be < 1 ms; median={samples[len(samples) // 2]:.3f} ms"
    assert info2["latency_ms"] < 5.0

    # Per-account badge: the labelled account is selected, the worst window wins.
    work = qb.read_provider_headroom("openai-codex", "work", now=now, allow_host=False)
    assert work["used_percent"] == pytest.approx(30.0)
    assert work["exhausted"] is False
    assert work["limiting_account"] == "work"
    personal = qb.read_provider_headroom("openai-codex", "personal", now=now, allow_host=False)
    assert personal["used_percent"] == pytest.approx(93.5)
    assert personal["exhausted"] is True
    assert personal["limiting_account"] == "personal"

    # Stale cache: read only when ctx.has_plugin("quota"); otherwise fall through to the host.
    stale_now = now + qb.QUOTA_CACHE_TTL_S + 120.0
    _write_quota_cache(
        quota_home,
        {"anthropic": {"label": "anthropic", "unavailable_reason": None, "windows": [_win("Session", 10.0, now + 900)]}},
        fetched_at=now,
    )
    host_snap = SimpleNamespace(
        provider="anthropic",
        fetched_at=datetime.fromtimestamp(now, tz=timezone.utc),
        windows=(SimpleNamespace(label="Session", used_percent=55.0, reset_at=datetime.fromtimestamp(now + 500, tz=timezone.utc), detail=None, scope="account"),),
        unavailable_reason=None,
        identity="acct-1",
    )
    host_calls: list[tuple] = []

    def _fetch(provider, *, read_only=False):
        host_calls.append((provider, read_only))
        return host_snap

    fake_mod = types.ModuleType("agent.account_usage")
    fake_mod.fetch_account_usage = _fetch  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "agent.account_usage", fake_mod)

    fresh_ctx = _Ctx()
    fresh_ctx.plugins.add("quota")
    stale_fallback = qb.read_provider_headroom("anthropic", ctx=_Ctx(), now=stale_now, allow_host=True)
    assert stale_fallback["source"] == "host"
    assert stale_fallback["used_percent"] == pytest.approx(55.0)
    assert host_calls == [("anthropic", True)], "the host fallback must be read_only=True"
    # With the quota plugin present the fresh-on-disk snapshot is honoured even when old.
    stale_ok = qb.read_provider_headroom("anthropic", ctx=fresh_ctx, now=stale_now, allow_host=False)
    assert stale_ok["source"] == "cache"
    assert stale_ok["stale"] is True
    assert stale_ok["used_percent"] == pytest.approx(10.0)


# ── 90% route fallback ───────────────────────────────────────────────────────
def test_90_percent_headroom_steps_down_to_healthier_route(quota_home):
    now = time.time()
    _write_quota_cache(
        quota_home,
        {
            "anthropic": {"label": "anthropic", "windows": [_win("Session", 93.0, now + 900)]},
            "openai": {"label": "openai", "windows": [_win("Session", 25.0, now + 900)]},
            "deepseek": {"label": "deepseek", "windows": [_win("Session", 5.0, now + 900)]},
        },
        fetched_at=now,
    )
    ctx = _Ctx()
    ctx.config["delegation.backends.model_map.options"] = {
        "fast": {"provider": "deepseek", "model": "deepseek-chat"},
        "mid": {"provider": "openai", "model": "gpt-mid"},
        "deep": {"provider": "anthropic", "model": "claude-opus"},
    }
    ctx.config["swarm_model_tiers"] = {
        "reasoning": {"provider": "anthropic", "model": "claude-sonnet", "reasoning_effort": "high"},
        "fast": {"provider": "deepseek", "model": "deepseek-chat", "reasoning_effort": "low"},
    }

    # Healthy provider keeps its route.
    keep = bridge.quota_route_decision(ctx, provider="openai", model="gpt-mid", fanout=8, now=now)
    assert keep["action"] == "keep"

    # 90%+ provider steps a high-fanout spawn down to the healthiest candidate route.
    decision = bridge.quota_route_decision(ctx, provider="anthropic", model="claude-sonnet", fanout=8, now=now)
    assert decision["action"] == "downshift"
    assert decision["reason"] == "quota_90"
    assert decision["provider"] == "anthropic"
    assert decision["new_provider"] == "deepseek"
    assert decision["new_model"] == "deepseek-chat"
    assert decision["used_percent"] == pytest.approx(93.0)
    assert {c["provider"] for c in decision["considered"]} == {"openai", "deepseek"}

    # The same guard is applied inside the tier resolver used by spawn/child builds.
    qb.clear_route_downshift()
    spec = bridge._resolve_model_tier_spec(
        ctx, "reasoning", role_profile="coder", scope_id="", fanout=8, now=now
    )
    assert spec["provider"] == "deepseek"
    assert spec["model"] == "deepseek-chat"
    assert spec["quota_fallback"]["action"] == "downshift"
    assert spec["quota_fallback"]["from_provider"] == "anthropic"

    # Below 90% no step-down occurs.
    _write_quota_cache(
        quota_home,
        {"anthropic": {"label": "anthropic", "windows": [_win("Session", 89.0, now + 900)]}},
        fetched_at=now,
    )
    qb.reset_for_tests()
    under = bridge.quota_route_decision(ctx, provider="anthropic", model="claude-sonnet", fanout=8, now=now)
    assert under["action"] == "keep"


# ── credential rotation + paused_quota_timer ─────────────────────────────────
def test_429_rotates_credential_before_parking(quota_home):
    now = time.time()
    _write_quota_cache(
        quota_home,
        {"anthropic": {"label": "anthropic", "windows": [_win("Session", 97.0, now + 600)]}},
        fetched_at=now,
    )
    calls: list[dict] = []

    class _Pool:
        def has_credentials(self):
            return True

        def current(self):
            return SimpleNamespace(id="cred-1")

        def mark_exhausted_and_rotate(self, **kwargs):
            calls.append(kwargs)
            return SimpleNamespace(id="cred-2")

    dec = bridge.quota_429_decision(
        "anthropic", model="claude-sonnet", routes=[], now=now, pool_loader=lambda _p: _Pool()
    )
    assert dec["action"] == "rotate"
    assert dec["credential_id"] == "cred-2"
    assert calls and calls[0]["status_code"] == 429

    class _SinglePool(_Pool):
        def mark_exhausted_and_rotate(self, **kwargs):
            return None

    park = bridge.quota_429_decision(
        "anthropic", model="claude-sonnet", routes=[], now=now, pool_loader=lambda _p: _SinglePool()
    )
    assert park["action"] == "park"
    assert park["park"] == "paused_quota_timer"
    assert park["wake_at"] == pytest.approx(now + 600 + 60, abs=1.0)


def test_all_routes_exhausted_parks_and_watchdog_wakes_at_reset_plus_60(env, monkeypatch):
    conn, ctx, home = env["conn"], env["ctx"], env["home"]
    now = time.time()
    reset_at = now + 120.0
    _write_quota_cache(
        home,
        {
            "acme-llm": {"label": "acme-llm", "windows": [_win("Session", 96.0, reset_at)]},
            "backup-llm": {"label": "backup-llm", "windows": [_win("Session", 95.0, reset_at + 30)]},
        },
        fetched_at=now,
    )
    ctx.config["delegation.backends.model_map.options"] = {
        "backup": {"provider": "backup-llm", "model": "backup-1"},
    }
    scope_id = "sw-v282a-quota-park"
    lane = "v282a_worker"
    _open_scope(conn, scope_id)
    _add_member(conn, scope_id, lane, role="coder", provider="acme-llm", model="acme-1")

    monkeypatch.setattr(
        qb,
        "rotate_credential_pool",
        lambda *a, **k: {"ok": True, "rotated": False, "reason": "no_alternate_credential"},
    )
    decision = bridge.quota_429_decision(
        "acme-llm", model="acme-1", ctx=ctx, scope_id=scope_id, now=now, routes=None, allow_host=False
    )
    assert decision["action"] == "park"
    assert decision["wake_at"] == pytest.approx(reset_at + 60.0, abs=1e-3)

    parked = bridge.park_for_quota_timer(conn, scope_id, scope_id, decision, lanes=[lane], ctx=ctx)
    assert parked["ok"] is True and parked["park"] == "paused_quota_timer"

    state = bus.scope_watchdog_state_get(conn, scope_id) or {}
    rec = state["paused_quota_timer"]
    assert rec["park"] == "paused_quota_timer"
    assert rec["provider"] == "acme-llm"
    assert rec["used_percent"] == pytest.approx(96.0)
    assert rec["reset_at"] == pytest.approx(reset_at, abs=1e-3)
    assert rec["wake_at"] == pytest.approx(reset_at + 60.0, abs=1e-3)
    assert rec["lanes"] == [lane]
    row = conn.execute(
        "SELECT state, pending_wake FROM roster WHERE scope_id=? AND child_session=?", (scope_id, lane)
    ).fetchone()
    assert row["state"] == "waiting" and int(row["pending_wake"]) == 1
    scope_row = conn.execute("SELECT watchdog_muted FROM scopes WHERE scope_id=?", (scope_id,)).fetchone()
    assert int(scope_row["watchdog_muted"]) == 1

    # Before wake_at: the sweep fires nothing and the lane stays parked.
    before = watchdog.run_once(
        conn, ctx=ctx, now=reset_at + 30.0, runtime_snapshot={}, live_activity={}, budget_s=5.0, use_cursor=False
    )
    assert not any(a.get("rule") == "paused_quota_timer_wake" for a in before)
    assert (bus.scope_watchdog_state_get(conn, scope_id) or {}).get("paused_quota_timer")

    # Still exhausted with a later reset_at → reschedule instead of waking a lane into a 429.
    moved_reset = reset_at + 300.0
    _write_quota_cache(
        home,
        {"acme-llm": {"label": "acme-llm", "windows": [_win("Session", 97.0, moved_reset)]}},
        fetched_at=reset_at + 60.0,
    )
    resched = watchdog.run_once(
        conn, ctx=ctx, now=reset_at + 61.0, runtime_snapshot={}, live_activity={}, budget_s=5.0, use_cursor=False
    )
    resched_acts = [a for a in resched if a.get("rule") == "paused_quota_timer_wake"]
    assert resched_acts and resched_acts[0]["status"] == "rescheduled"
    assert resched_acts[0]["wake_at"] == pytest.approx(moved_reset + 60.0, abs=1e-3)
    assert env["wakes"] == []

    # Cache shows the window reset → alarm fires, state clears, scope unmutes, lane is woken.
    _write_quota_cache(
        home,
        {"acme-llm": {"label": "acme-llm", "windows": [_win("Session", 0.0, moved_reset + 3600)]}},
        fetched_at=moved_reset + 60.0,
    )
    fired = watchdog.run_once(
        conn, ctx=ctx, now=moved_reset + 61.0, runtime_snapshot={}, live_activity={}, budget_s=5.0, use_cursor=False
    )
    wake_acts = [a for a in fired if a.get("rule") == "paused_quota_timer_wake"]
    assert wake_acts and wake_acts[0]["status"] == "woken"
    assert lane in wake_acts[0]["woken"]
    assert not (bus.scope_watchdog_state_get(conn, scope_id) or {}).get("paused_quota_timer")
    assert int(conn.execute("SELECT watchdog_muted FROM scopes WHERE scope_id=?", (scope_id,)).fetchone()[0]) == 0
    assert env["wakes"], "the watchdog wake must re-wake the parked lane"
    assert any(kw.get("reason") == "quota_resume" for _a, kw in env["wakes"])


def test_api_request_error_hook_parks_and_downshifts_routes(env, monkeypatch):
    conn, ctx, home = env["conn"], env["ctx"], env["home"]
    now = time.time()
    reset_at = now + 240.0
    _write_quota_cache(
        home,
        {"acme-llm": {"label": "acme-llm", "windows": [_win("Session", 92.0, reset_at)]}},
        fetched_at=now,
    )
    monkeypatch.setattr(
        qb,
        "rotate_credential_pool",
        lambda *a, **k: {"ok": True, "rotated": False, "reason": "no_alternate_credential"},
    )
    scope_id = "sw-v282a-hook-park"
    lane = "v282a_worker"
    _open_scope(conn, scope_id)
    _add_member(conn, scope_id, lane, role="coder", provider="acme-llm", model="acme-1")
    rs._session_coords_set(lane, scope_id, scope_id)
    rs._record_session_role_profile(lane, "coder")

    ctx.hooks["api_request_error"](
        session_id=lane, model="acme-1", provider="acme-llm", status_code=429, reason="rate_limit"
    )
    rec = (bus.scope_watchdog_state_get(conn, scope_id) or {}).get("paused_quota_timer")
    assert rec and rec["park"] == "paused_quota_timer"
    assert rec["wake_at"] == pytest.approx(reset_at + 60.0, abs=1.0)
    assert lane in rec["lanes"]

    # With a healthier route configured, the 429 hook records a downshift instead of parking.
    other_scope = "sw-v282a-hook-shift"
    other_lane = "v282a_pri"
    _open_scope(conn, other_scope)
    _add_member(conn, other_scope, other_lane, role="coder", provider="acme-llm", model="acme-1")
    ctx.config["delegation.backends.model_map.options"] = {
        "backup": {"provider": "backup-llm", "model": "backup-1"},
    }
    _write_quota_cache(
        home,
        {
            "acme-llm": {"label": "acme-llm", "windows": [_win("Session", 93.0, reset_at)]},
            "backup-llm": {"label": "backup-llm", "windows": [_win("Session", 12.0, reset_at)]},
        },
        fetched_at=now,
    )
    qb.reset_for_tests()
    rs._session_coords_set(other_lane, other_scope, other_scope)
    ctx.hooks["api_request_error"](
        session_id=other_lane, model="acme-1", provider="acme-llm", status_code=429, reason="rate_limit"
    )
    st = bus.scope_watchdog_state_get(conn, other_scope) or {}
    assert "paused_quota_timer" not in st
    shift = st.get("quota_route_downshift") or {}
    assert shift.get("new_provider") == "backup-llm"
    assert shift.get("new_model") == "backup-1"
    override = qb.route_override_for("acme-llm", scope_id=other_scope, now=now)
    assert override and override["new_provider"] == "backup-llm"


# ── 15% close reserve / 75% and 85% budget bands ─────────────────────────────
def test_15_percent_reserve_landing_at_cap():
    limits = {"max_cost_usd": 10.0}
    cap = tab.resolve_scope_budget_cap(limits, runtime_cfg={})
    assert cap["max_cost_usd"] == pytest.approx(10.0)
    assert cap["cost_reserve_usd"] == pytest.approx(1.5)
    assert cap["cost_builder_cap_usd"] == pytest.approx(8.5)
    assert cap["reserve_active"] is True

    phases = {
        0.0: "ok",
        7.49: "ok",
        7.5: "downshift",
        8.49: "downshift",
        8.5: "wrapup",
        9.99: "wrapup",
        10.0: "exhausted",
    }
    for spent, want in phases.items():
        sn = tab.evaluate_scope_budget({"cost_usd": spent}, limits, runtime_cfg={})
        assert sn["phase"] == want, (spent, sn["phase"])

    sn_85 = tab.evaluate_scope_budget({"cost_usd": 8.5}, limits, runtime_cfg={})
    # Builders stop at the 85% line; the 15% reserve stays available to the close roles.
    builder = tab.decide_budget_for_role(sn_85, "coder")
    helper = tab.decide_budget_for_role(sn_85, "briefer")
    verifier = tab.decide_budget_for_role(sn_85, "verifier")
    judge = tab.decide_budget_for_role(sn_85, "judge")
    synth = tab.decide_budget_for_role(sn_85, "synthesizer")
    assert builder["allowed"] is False and builder["reason"] == "reserve_locked"
    assert "15%" in builder["message"]
    assert helper["allowed"] is False
    assert verifier["allowed"] is True and verifier["reserve_role"] is True
    assert judge["allowed"] is True and synth["allowed"] is True
    assert sn_85["builder_cap_usd"] == pytest.approx(8.5)
    assert sn_85["verifier_cap_usd"] == pytest.approx(10.0)
    assert sn_85["reserve_remaining_usd"] == pytest.approx(1.5)

    # Reserve landing: verifier spends the reserved 15% after builders stopped at 85%,
    # landing verified work cleanly before the 100% freeze.
    landed = tab.evaluate_scope_budget({"cost_usd": 9.4}, limits, runtime_cfg={})
    assert landed["phase"] == "wrapup"
    assert tab.decide_budget_for_role(landed, "verifier")["allowed"] is True
    assert landed["reserve_remaining_usd"] == pytest.approx(0.6)
    at_cap = tab.evaluate_scope_budget({"cost_usd": 10.0}, limits, runtime_cfg={})
    assert at_cap["phase"] == "exhausted"
    assert tab.decide_budget_for_role(at_cap, "verifier")["allowed"] is False
    assert tab.decide_budget_for_role(at_cap, "synthesizer")["allowed"] is False

    # Token ceilings follow the identical 85/15 split.
    tok = tab.evaluate_scope_budget({"uncached_tokens": 850}, {"max_tokens": 1000}, runtime_cfg={})
    assert tok["phase"] == "wrapup"
    assert tok["builder_cap_tokens"] == 850 and tok["verifier_cap_tokens"] == 1000
    assert tok["limits"]["tokens_reserve"] == 150


def test_zero_means_unlimited(monkeypatch):
    monkeypatch.delenv("HERMES_SWARM_MAX_TOKENS", raising=False)
    # Explicit 0 ceilings on the scope and 0 plugin defaults = unlimited (no reserve, no phase gate).
    cap = tab.resolve_scope_budget_cap(
        {"max_cost_usd": 0.0, "max_tokens": 0},
        runtime_cfg={"max_cost_usd_default": 0.0, "max_tokens_default": 0},
    )
    assert cap["cost_unlimited"] is True and cap["tokens_unlimited"] is True
    assert cap["reserve_active"] is False and cap["reserve_fraction"] == 0.0
    sn = tab.evaluate_scope_budget(
        {"cost_usd": 999.0, "uncached_tokens": 10_000_000},
        {"max_cost_usd": 0.0, "max_tokens": 0},
        runtime_cfg={"max_cost_usd_default": 0.0, "max_tokens_default": 0},
    )
    assert sn["phase"] == "unlimited"
    assert sn["ratio"] is None and sn["percent"] is None
    assert tab.decide_budget_for_role(sn, "coder")["allowed"] is True
    assert tab.downshift_for_budget("", "briefer")["downshift"] is False

    # "off"/"unlimited" token strings parse as 0 (unlimited); a non-zero config cap applies.
    monkeypatch.setenv("HERMES_SWARM_MAX_TOKENS", "off")
    assert tab.resolve_scope_budget_cap({}, runtime_cfg={})["tokens_unlimited"] is True
    monkeypatch.setenv("HERMES_SWARM_MAX_TOKENS", "4k")
    cap_cfg = tab.resolve_scope_budget_cap({}, runtime_cfg={"max_cost_usd_default": 2.0})
    assert cap_cfg["max_tokens"] == 4000 and cap_cfg["max_cost_usd"] == pytest.approx(2.0)
    sn_cfg = tab.evaluate_scope_budget(
        {"cost_usd": 1.0, "uncached_tokens": 3500},
        {},
        runtime_cfg={"max_cost_usd_default": 2.0},
    )
    assert sn_cfg["phase"] == "wrapup"  # 3500/4000 = 87.5% via the token ceiling
    assert sn_cfg["reserve_active"] is True


def _seed_budget_scope(env, scope_id: str, limits: dict, *, owner: str = "v282a_pri") -> None:
    conn = env["conn"]
    _open_scope(conn, scope_id, owner)
    bus.record_usage_and_check_budget(conn, scope_id, limits=limits)
    conn.commit()


def test_budget_hook_persists_phases_and_downshifts_route(env):
    conn, ctx = env["conn"], env["ctx"]
    worker = "v282a_worker"
    scope_id = "sw-v282a-budget-phase"
    _seed_budget_scope(env, scope_id, {"max_cost_usd": 10.0})
    _add_member(conn, scope_id, worker, role="coder", provider="reasonp", model="big")
    _add_member(conn, scope_id, "v282a_verifier", role="verifier", provider="reasonp", model="big")
    rs._session_coords_set(worker, scope_id, scope_id)
    rs._record_session_role_profile(worker, "coder")
    rs.clear_scope_usage_buffer(scope_id)

    ctx.config["swarm_model_tiers"] = {
        "reasoning": {"provider": "reasonp", "model": "big", "reasoning_effort": "high"},
        "fast": {"provider": "fastp", "model": "small", "reasoning_effort": "high"},
    }

    # First API request loads the scope snapshot into the RAM buffer (usage 0, limits $10).
    ctx.hooks["pre_api_request"](session_id=worker)
    ctx.hooks["post_api_request"](
        session_id=worker, model="big", usage={"input_tokens": 100, "output_tokens": 20, "cost_usd": 7.6}
    )
    snap_down = tab.budget_snapshot_for_scope(scope_id)
    assert snap_down and snap_down["phase"] == "downshift"
    rec_down = (bus.scope_watchdog_state_get(conn, scope_id) or {}).get("budget_reserve")
    assert rec_down and rec_down["phase"] == "downshift" and rec_down["reserve_fraction"] == pytest.approx(0.15)

    # 75% band: helpers downshift to the fast route and effort is clamped one step.
    helper_spec = bridge._resolve_model_tier_spec(
        ctx, "reasoning", role_profile="briefer", scope_id=scope_id
    )
    assert helper_spec["budget_phase"] == "downshift"
    assert helper_spec["budget_downshift"] is True
    assert helper_spec["model"] == "small" and helper_spec["provider"] == "fastp"
    assert helper_spec["reasoning_effort"] == "medium"
    # A builder at 75% keeps its route but gets its effort clamped.
    builder_spec = bridge._resolve_model_tier_spec(ctx, "reasoning", role_profile="coder", scope_id=scope_id)
    assert builder_spec["model"] == "big" and builder_spec["provider"] == "reasonp"
    assert builder_spec["reasoning_effort"] == "medium"
    assert "budget_locked" not in builder_spec or builder_spec.get("budget_locked") is not True

    # Cross 85%: wrap-up directive persisted, builder locked out of the reserve, close role allowed.
    ctx.hooks["pre_api_request"](session_id=worker)
    ctx.hooks["post_api_request"](
        session_id=worker, model="big", usage={"input_tokens": 100, "output_tokens": 20, "cost_usd": 1.0}
    )
    snap_wrap = tab.budget_snapshot_for_scope(scope_id)
    assert snap_wrap and snap_wrap["phase"] == "wrapup"
    rec_wrap = (bus.scope_watchdog_state_get(conn, scope_id) or {}).get("budget_reserve")
    assert rec_wrap and rec_wrap["phase"] == "wrapup"
    assert rec_wrap["builder_cap_usd"] == pytest.approx(8.5)
    assert "15%" in rec_wrap["directive"]
    ev = conn.execute(
        "SELECT payload_json FROM events WHERE scope_id=? AND event_type='scope.budget_wrapup'", (scope_id,)
    ).fetchone()
    assert ev is not None and "15%" in str(ev["payload_json"])

    briefer_adj = tab.downshift_for_budget(scope_id, "briefer")
    assert briefer_adj["use_fast_route"] is True and briefer_adj["effort_steps_down"] == 1
    coder_adj = tab.downshift_for_budget(scope_id, "coder")
    assert coder_adj["allowed"] is False and coder_adj["use_fast_route"] is True
    assert coder_adj["effort_steps_down"] == 2
    verifier_adj = tab.downshift_for_budget(scope_id, "verifier")
    assert verifier_adj["allowed"] is True and verifier_adj["downshift"] is False
    assert verifier_adj["effort_steps_down"] == 0

    # At 85% the builder route downshifts to fast with a 2-step effort clamp; reserve stays put.
    builder_wrap = bridge._resolve_model_tier_spec(ctx, "reasoning", role_profile="coder", scope_id=scope_id)
    assert builder_wrap["model"] == "small" and builder_wrap["provider"] == "fastp"
    assert builder_wrap["reasoning_effort"] == "low"
    assert builder_wrap.get("budget_locked") is True
    verifier_wrap = bridge._resolve_model_tier_spec(ctx, "reasoning", role_profile="verifier", scope_id=scope_id)
    assert verifier_wrap["model"] == "big" and verifier_wrap["provider"] == "reasonp"
    assert verifier_wrap["reasoning_effort"] == "high"
    assert verifier_wrap.get("budget_locked") is not True

    # _resolve_reasoning_effort clamps an explicit effort when no tier effort was pre-clamped.
    profile = bridge.resolve_role_profile("briefer")
    eff = bridge._resolve_reasoning_effort(
        ctx,
        profile,
        {"model": "big", "provider": "reasonp", "_budget_scope_id": scope_id},
        overrides={"reasoning_effort": "high"},
        packet={},
    )
    assert eff == "medium"
    reserve_prof = bridge.resolve_role_profile("verifier")
    eff_reserve = bridge._resolve_reasoning_effort(
        ctx,
        reserve_prof,
        {"model": "big", "provider": "reasonp", "_budget_scope_id": scope_id},
        overrides={"reasoning_effort": "high"},
        packet={},
    )
    assert eff_reserve == "high"


def test_price_usage_via_host_uses_cost_result(monkeypatch):
    class _FakeCostResult:
        def __init__(self, amount):
            self.amount_usd = amount
            self.status = "known"
            self.source = "table"
            self.label = "$0.0123"

    class _FakeCanonical:
        def __init__(self, **kw):
            self.kw = kw

    calls: list[dict] = []

    def _estimate(model_name, usage, *, provider=None, base_url=None, api_key=None):
        calls.append({"model": model_name, "provider": provider, "base_url": base_url, "api_key": api_key})
        return _FakeCostResult(0.0123)

    pricing_mod = types.ModuleType("agent.usage_pricing")
    pricing_mod.CostResult = _FakeCostResult  # type: ignore[attr-defined]
    pricing_mod.CanonicalUsage = _FakeCanonical  # type: ignore[attr-defined]
    pricing_mod.estimate_usage_cost = _estimate  # type: ignore[attr-defined]
    pricing_mod.normalize_usage = lambda *_a, **_k: _FakeCanonical()  # type: ignore[attr-defined]
    aux_mod = types.ModuleType("agent.aux_accounting")
    aux_mod.main_endpoint_pricing_key = lambda base_url: "key-for-main"  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "agent.usage_pricing", pricing_mod)
    monkeypatch.setitem(sys.modules, "agent.aux_accounting", aux_mod)

    out = tab.price_usage_via_host(
        {"input_tokens": 1000, "output_tokens": 200},
        model="gpt-5",
        provider="openai",
        base_url="https://api.example.test/v1",
    )
    assert out["ok"] is True
    assert out["cost_usd"] == pytest.approx(0.0123)
    assert out["status"] == "known" and out["source"] == "table"
    assert calls and calls[0]["api_key"] == "key-for-main"
    assert calls[0]["model"] == "gpt-5"

    # Without a model or host module the helper fails open.
    assert tab.price_usage_via_host({}, model="")["ok"] is False
