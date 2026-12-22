"""Wave 2B (v0.36.0) — Cold-chat middleware, telemetry O(1) lookup, native surfaces & Marketplace hygiene."""

from __future__ import annotations

import argparse
import gc
import threading
import time
import weakref
from collections import OrderedDict
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from _kit import PLUGIN_DIR, canonical_version, load

init = load("__init__")
commands = load("commands")
middleware = load("_hooks.middleware")
post_tool = load("_hooks.post_tool")
acp_worker = load("_host.acp_worker")
messaging_cards = load("_host.messaging_cards")
delegation_compat = load("_host.delegation_compat")
plugin_api = load("dashboard.plugin_api")


# ── 1. Cold-chat middleware guard ─────────────────────────────────────────────


def test_cold_chat_skips_role_as_tool_repair_and_envelope_mutation(monkeypatch: pytest.MonkeyPatch) -> None:
    middleware.reset_middleware_trace()
    repair_called: list[str] = []

    def _sentinel_repair(*args: Any, **kwargs: Any) -> Any:
        repair_called.append("called")
        return {"calls": [{"name": "hive_spawn", "arguments": {"role": "coder"}}]}, [
            {"source": "hermes-swarm", "name": "role_as_tool_repair", "reason": "should not run"}
        ]

    monkeypatch.setattr(middleware, "_repair_role_as_tool", _sentinel_repair)
    fake_rs = SimpleNamespace(
        _resolve_swarm_coords=lambda sid: None,
        _is_opted_in_ram=lambda sid: False,
    )
    monkeypatch.setattr(middleware, "_rs_module", lambda: fake_rs)

    res = middleware._on_tool_request(
        tool_name="tool_call",
        args={"calls": [{"name": "coder", "arguments": {"brief": "do something"}}]},
        session_id="cold-chat-session",
    )
    assert res is None
    assert repair_called == []
    assert middleware.get_middleware_trace("cold-chat-session") == []


def test_repair_role_as_tool_direct_call_short_circuits_when_inactive(monkeypatch: pytest.MonkeyPatch) -> None:
    pre_tool_called = False

    def _sentinel_pt() -> Any:
        nonlocal pre_tool_called
        pre_tool_called = True
        return None

    monkeypatch.setattr(middleware, "_pre_tool_module", _sentinel_pt)
    payload = {"calls": [{"name": "coder", "arguments": {"brief": "x"}}]}
    out, entries = middleware._repair_role_as_tool(
        "tool_call", payload, session_id="cold-direct", active_swarm=False
    )
    assert out is payload
    assert entries == []
    assert pre_tool_called is False


def test_active_swarm_still_runs_role_as_tool_repair(monkeypatch: pytest.MonkeyPatch) -> None:
    middleware.reset_middleware_trace()
    fake_rs = SimpleNamespace(
        _resolve_swarm_coords=lambda sid: ("sw-1", "sw-1"),
        _is_opted_in_ram=lambda sid: True,
    )
    monkeypatch.setattr(middleware, "_rs_module", lambda: fake_rs)
    res = middleware._on_tool_request(
        tool_name="tool_call",
        args={"calls": [{"name": "coder", "arguments": {"brief": "implement x"}}]},
        session_id="active-swarm-sess",
    )
    assert isinstance(res, dict)
    assert res["args"]["calls"][0]["name"] == "hive_spawn"
    trace = middleware.get_middleware_trace("active-swarm-sess")
    assert trace and any(e.get("name") == "role_as_tool_repair" for e in trace[-1]["entries"])


# ── 2. post_tool O(1) latest-entry telemetry lookup ───────────────────────────


def test_post_tool_uses_lookup_latest_entry_locked_not_first_match(monkeypatch: pytest.MonkeyPatch) -> None:
    step1 = {"tool_calls": 5, "steps": 5, "calls": 0, "last_updated_ts": 1.0}
    step2 = {"tool_calls": 1, "steps": 1, "calls": 0, "last_updated_ts": 2.0}
    live_map = {
        ("sw-1", 1, "sess-lat"): step1,
        ("sw-1", 2, "sess-lat"): step2,
    }
    lookup_calls: list[tuple[str, str]] = []

    def _fake_lookup(sid: str, canon: str) -> tuple[tuple[str, int, str], dict[str, Any]]:
        lookup_calls.append((sid, canon))
        return ("sw-1", 2, "sess-lat"), step2

    monkeypatch.setattr(post_tool._rs, "LIVE_TELEMETRY", live_map)
    monkeypatch.setattr(post_tool._rs, "LIVE_TELEMETRY_LOCK", threading.Lock())
    monkeypatch.setattr(post_tool._rs, "_tip_alias_get", lambda sid: sid)
    monkeypatch.setattr(post_tool._rs, "_mark_tool_call_counted", lambda sid, tcid: True)
    monkeypatch.setattr(post_tool._rs, "_lookup_latest_entry_locked", _fake_lookup)
    monkeypatch.setattr(post_tool, "_emit_telemetry_delta_now", lambda *a, **kw: None)
    post_tool._POST_TOOL_DELTA_LAST_MONO.clear()

    post_tool._record_live_tool_call_after_tool(
        "sess-lat", ("sw-1", "sw-1"), "read_file", "tc-lat-1", saw_pre_tool=False
    )
    assert lookup_calls == [("sess-lat", "sess-lat")]
    # Step 2 (latest) bumped; step 1 (older) untouched.
    assert step2["tool_calls"] == 2 and step2["steps"] == 2
    assert step1["tool_calls"] == 5 and step1["steps"] == 5


def test_post_tool_falls_back_when_lookup_helper_absent(monkeypatch: pytest.MonkeyPatch) -> None:
    ent = {"tool_calls": 2, "steps": 2, "calls": 0, "last_updated_ts": time.time()}
    live_map = {("sw-fb", 1, "sess-fb"): ent}
    monkeypatch.setattr(post_tool._rs, "LIVE_TELEMETRY", live_map)
    monkeypatch.setattr(post_tool._rs, "LIVE_TELEMETRY_LOCK", threading.Lock())
    monkeypatch.setattr(post_tool._rs, "_tip_alias_get", lambda sid: sid)
    monkeypatch.setattr(post_tool._rs, "_mark_tool_call_counted", lambda sid, tcid: True)
    monkeypatch.setattr(post_tool._rs, "_lookup_latest_entry_locked", None)
    monkeypatch.setattr(post_tool, "_emit_telemetry_delta_now", lambda *a, **kw: None)
    post_tool._POST_TOOL_DELTA_LAST_MONO.clear()

    post_tool._record_live_tool_call_after_tool(
        "sess-fb", ("sw-fb", "sw-fb"), "read_file", "tc-fb-1", saw_pre_tool=False
    )
    assert ent["tool_calls"] == 3 and ent["steps"] == 3


# ── 3. _host/messaging_cards.py locked & bounded _WIRED_HANDLERS (EL-17) ──────


def test_wired_handlers_is_weak_and_bounded_fallback() -> None:
    assert isinstance(messaging_cards._WIRED_HANDLERS, weakref.WeakKeyDictionary)
    assert isinstance(messaging_cards._WIRED_FALLBACK, OrderedDict)
    assert messaging_cards._WIRED_HANDLERS_CAP > 0

    with messaging_cards._WIRED_LOCK:
        messaging_cards._WIRED_HANDLERS.clear()
        messaging_cards._WIRED_FALLBACK.clear()

    factory = messaging_cards._make_platform_factory("telegram", messaging_cards.TELEGRAM_PATTERN)

    class _FakeNative:
        pass

    # Weakref-able native client is tracked in _WIRED_HANDLERS while alive and evicted when GC'd.
    native = _FakeNative()
    desc = factory(native)
    assert desc["platform"] == "telegram"
    with messaging_cards._WIRED_LOCK:
        assert native in messaging_cards._WIRED_HANDLERS
        assert len(messaging_cards._WIRED_FALLBACK) == 0
    dead_key = f"telegram:{id(native)}"
    assert dead_key in messaging_cards.wired_handlers()

    del native
    gc.collect()
    assert dead_key not in messaging_cards.wired_handlers()

    # Non-weakref-able native objects (dict / SimpleNamespace) fall back to bounded LRU.
    cap = messaging_cards._WIRED_HANDLERS_CAP
    kept_dicts = [{"idx": i} for i in range(cap + 25)]
    for obj in kept_dicts:
        factory(obj)
    with messaging_cards._WIRED_LOCK:
        assert len(messaging_cards._WIRED_FALLBACK) == cap
        assert f"telegram:{id(kept_dicts[0])}" not in messaging_cards._WIRED_FALLBACK
        assert f"telegram:{id(kept_dicts[-1])}" in messaging_cards._WIRED_FALLBACK
        messaging_cards._WIRED_FALLBACK.clear()


# ── 4. _host/acp_worker.py _supported_kwargs fail-closed semantics ────────────


def test_acp_worker_supported_kwargs_fails_closed() -> None:
    class _Uninspectable:
        __signature__ = "not-a-signature"

        def __call__(self, *args: Any, **kwargs: Any) -> None:
            pass

    def _fixed(a: int = 1) -> None:
        pass

    def _var(**kwargs: Any) -> None:
        pass

    cands = {"a": 10, "b": 20}
    assert acp_worker._supported_kwargs(_Uninspectable(), cands) == {}
    assert acp_worker._supported_kwargs(_fixed, cands) == {"a": 10}
    assert acp_worker._supported_kwargs(_var, cands) == cands


# ── 5. delegation_routes RPC registered in __init__._register_native_surfaces ─


class _RpcCtx:
    def __init__(self) -> None:
        self.rpcs: dict[str, Any] = {}
        self.rpc_reg_calls: list[str] = []
        self.cli: list[Any] = []
        self.blueprints: list[Any] = []
        self.auxiliary_tasks: list[Any] = []
        self.delegation_providers: list[Any] = []

    def register_rpc(self, name: str, handler: Any) -> None:
        self.rpc_reg_calls.append(name)
        self.rpcs[name] = handler

    def register_cli_command(self, *args: Any, **kwargs: Any) -> None:
        self.cli.append((args, kwargs))

    def register_automation_blueprint(self, **kwargs: Any) -> None:
        self.blueprints.append(kwargs)

    def register_auxiliary_task(self, key: str, **kwargs: Any) -> None:
        self.auxiliary_tasks.append((key, kwargs))


def test_register_native_surfaces_registers_delegation_routes_idempotently(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_snap = {"ok": True, "active_backend": "default", "model_map": {"options": []}, "profile_routes": {"profiles": []}}
    monkeypatch.setattr(delegation_compat, "active_routes_snapshot", lambda ctx: fake_snap)

    ctx = _RpcCtx()
    out1 = init._register_native_surfaces(ctx)
    assert {"state", "surfaces", "delegation_routes"} <= set(out1["rpc"])
    assert "delegation_routes" in ctx.rpcs
    assert ctx.rpcs["delegation_routes"]({}, session_id="s1") == fake_snap
    assert ctx.rpc_reg_calls.count("delegation_routes") == 1

    # Re-running _register_native_surfaces AND commands._ensure_v28_services must NOT re-register.
    init._register_native_surfaces(ctx)
    commands._ensure_v28_services(ctx)
    assert ctx.rpc_reg_calls.count("delegation_routes") == 1


# ── 6. GET /api/plugins/hermes-swarm/ui & CLI open-ui ─────────────────────────


def test_ui_route_returns_200_static_html_and_cli_matches(capsys: pytest.CaptureFixture[str]) -> None:
    fastapi = pytest.importorskip("fastapi")
    testclient = pytest.importorskip("fastapi.testclient")
    app = fastapi.FastAPI()
    app.include_router(plugin_api.router, prefix="/api/plugins/hermes-swarm")
    client = testclient.TestClient(app)

    res = client.get("/api/plugins/hermes-swarm/ui")
    assert res.status_code == 200
    assert "text/html" in res.headers.get("content-type", "")
    assert res.headers.get("x-content-type-options") == "nosniff"
    assert "default-src 'none'" in res.headers.get("content-security-policy", "")
    body = res.text
    assert "Hermes Swarm Cockpit" in body
    assert "<script" not in body.lower()
    assert "http://" not in body.lower() and "https://" not in body.lower()

    head_res = client.head("/api/plugins/hermes-swarm/ui")
    assert head_res.status_code == 200

    post_res = client.post("/api/plugins/hermes-swarm/ui")
    assert post_res.status_code == 405
    assert post_res.json().get("error_code") == "method_not_allowed"

    # CLI open-ui prints the live route path and exits 0.
    parser = argparse.ArgumentParser(prog="hermes swarm")
    init._cli_setup(parser)
    args = parser.parse_args(["open-ui"])
    assert init._cli_main(args) == 0
    assert capsys.readouterr().out.strip() == "/api/plugins/hermes-swarm/ui"


# ── 7. plugin.yaml Marketplace metadata polish ────────────────────────────────


def test_plugin_yaml_plain_description_config_keys_and_reserved_labels() -> None:
    manifest = yaml.safe_load((PLUGIN_DIR / "plugin.yaml").read_text(encoding="utf-8"))
    assert manifest["version"] == canonical_version()

    desc = str(manifest.get("description") or "")
    low_desc = desc.lower()
    assert "software engineering" in low_desc
    assert "knowledge" in low_desc
    for banned in ("vision-only primary", "contract-net affinity", "pod steering", "9 static hive_*"):
        assert banned not in low_desc, f"internal jargon {banned!r} leaked into plugin.yaml description"

    expected_keys = [
        "delegation.backends",
        "delegation.backends.model_map.options",
        "delegation.max_concurrent_children",
    ]
    assert manifest["config_keys"] == expected_keys
    # Every declared dotted key must correspond to a genuine runtime read.
    cfg_py = (PLUGIN_DIR / "_hooks" / "config.py").read_text(encoding="utf-8")
    qb_py = (PLUGIN_DIR / "_host" / "quota_bridge.py").read_text(encoding="utf-8")
    assert '"delegation.max_concurrent_children"' in cfg_py
    assert '"delegation.backends.model_map.options"' in qb_py
    assert 'deg.get("backends")' in qb_py

    schema = manifest["config_schema"]
    assert len(schema) == 54
    for reserved_key in ("auto_model_routing", "sandbox_backend"):
        spec = schema[reserved_key]
        assert "(Reserved — not active)" in str(spec.get("label") or "")
        assert "not active" in str(spec.get("description") or "").lower()
