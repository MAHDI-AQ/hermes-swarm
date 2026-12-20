"""Wave 29.5 — live wiring for the deferred v0.28 hooks.

Hermetic: throwaway ``HERMES_HOME`` + SQLite bus, zero LLM/network calls, fake host context.

| behaviour | test |
|---|---|
| ``preflight_spend_shield`` blocks a real ``/swarm`` launch on cancel, allows on auto-route, and applies the proportional spawn/token envelope | ``test_swarm_launch_preflight_spend_shield_and_proportional_envelope`` |
| close-time ``repo_janitor`` sweep, ``.swarm/wiki/INDEX.md`` update, TDD tamper check and async ``@steward`` dispatch (``ctx.register_idle_task``) fire on a real ``/swarm stop`` | ``test_swarm_stop_runs_close_time_hooks_and_steward_idle_task`` |
| standalone ``POST /artifact/inline-edit`` is mounted on the gateway router | ``test_artifact_inline_edit_is_mounted_on_gateway_router`` |
| cold-chat discoverability hint for an un-armed multi-agent ask (never arms) | ``test_cold_chat_multi_agent_ask_gets_swarm_hint_without_arming`` |
| ``ctx.register_session_env`` gets the SSH devbox resolver and the plugin-owned locale catalogs register via ``ctx.register_locale`` with no host locale-key warning | ``test_register_wires_ssh_env_and_plugin_locale_catalogs`` |
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import sys
import types
from pathlib import Path

import pytest
from _kit import authed_app, load

bus = load("bus")
tools = load("tools")
init = load("__init__")
commands = load("commands")
loop_driver = load("loop_driver")
janitor = load("_hygiene.repo_janitor")
tdd_gate = load("_se.tdd_gate")
wiki = load("_spaces.wiki")
plugin_api = load("dashboard.plugin_api")
routes_write = load("dashboard.routes_write")
tb = load("_hooks.telemetry_budget")

PLUGIN_DIR = Path(__file__).resolve().parents[1]
SID = "sess-w295"
GOAL = (
    "Build a multi-surface release dashboard with a CLI flag parser, a JSON report writer, "
    "a docs page, and a pytest suite covering edge ordering, escaping and concurrency "
    "obligations across the app, docs and tests surfaces."
)


# ── host wiring helpers ───────────────────────────────────────────────────────


class _FakeUsage:
    def __init__(self, input_tokens=0, output_tokens=0, cache_read_tokens=0, cache_write_tokens=0, reasoning_tokens=0, request_count=1):
        self.input_tokens = int(input_tokens)
        self.output_tokens = int(output_tokens)
        self.cache_read_tokens = int(cache_read_tokens)
        self.cache_write_tokens = int(cache_write_tokens)
        self.reasoning_tokens = int(reasoning_tokens)
        self.request_count = int(request_count)


class _FakeCostResult:
    def __init__(self, amount_usd):
        self.amount_usd = amount_usd
        self.status = "estimated"
        self.source = "fake_pricing"
        self.label = "fake"


@contextlib.contextmanager
def _fake_pricing():
    """Install a deterministic ``agent.usage_pricing`` module (no network, no host needed)."""
    mod = types.ModuleType("agent.usage_pricing")
    mod.CanonicalUsage = _FakeUsage

    def _estimate(model, cu, **kwargs):
        amount = (cu.input_tokens + cu.cache_write_tokens) * 1e-5 + (
            cu.output_tokens + cu.cache_read_tokens + cu.reasoning_tokens
        ) * 2e-5
        return _FakeCostResult(amount)

    mod.estimate_usage_cost = _estimate
    previous = sys.modules.get("agent.usage_pricing")
    sys.modules["agent.usage_pricing"] = mod
    try:
        yield mod
    finally:
        if previous is None:
            sys.modules.pop("agent.usage_pricing", None)
        else:
            sys.modules["agent.usage_pricing"] = previous


class _Ctx:
    """Host-shaped PluginContext: real dispatch, recorded injection, idle task, ask_choice."""

    def __init__(self, cwd: Path, *, answer="proceed", config: dict | None = None):
        self._cwd = str(cwd)
        self.answer = answer
        self.asks: list[tuple[str, list]] = []
        self.config = {
            "claims_enforce": "refuse",
            "activation_mode": "dynamic",
            "qa_gate_mode": "strict",
            "confirm_above_usd": 0.01,
            **(config or {}),
        }
        self.tools: list[dict] = []
        self.hooks: dict[str, object] = {}
        self.commands: dict[str, dict] = {}
        self.skills: dict[str, object] = {}
        self.prompt_sections: dict[str, object] = {}
        self.session_env: list[tuple[tuple, object]] = []
        self.locales: list[dict] = []
        self.idle_tasks: list[tuple[str, object]] = []
        self.injected: list[tuple[str, str]] = []
        self.tool_calls: list[tuple[str, dict, str]] = []
        self._seq = 0

    def get_config(self, key: str, default=None):
        return self.config.get(key, default)

    def session_cwd(self) -> str:
        return self._cwd

    def register_tool(self, *, name, toolset, schema, handler):
        self.tools.append({"name": name, "toolset": toolset, "schema": schema, "handler": handler})

    def register_hook(self, name, fn):
        self.hooks[name] = fn

    def register_command(self, name, fn, **kwargs):
        self.commands[name] = {"fn": fn, **kwargs}

    def register_skill(self, name, path):
        self.skills[name] = path

    def register_system_prompt_section(self, name, fn, **kwargs):
        self.prompt_sections[name] = fn

    def on_unload(self, fn):
        pass

    def register_session_env(self, names, resolver):
        self.session_env.append((tuple(names), resolver))

    def register_locale(self, lang, source, *, endonym=None, rtl=False, surface="core"):
        self.locales.append({"lang": lang, "source": str(source), "endonym": endonym, "rtl": rtl, "surface": surface})

    def register_idle_task(self, name, fn):
        self.idle_tasks.append((name, fn))

    def ask_choice(self, question, choices):
        self.asks.append((question, list(choices)))
        return self.answer

    def inject_message(self, content, *, session_key=""):
        self.injected.append((session_key, content))
        return True

    def dispatch_tool(self, name, args=None, *, session_id=""):
        payload = dict(args or {})
        # Wave 30.1A: hive_scope(launch) defaults to wait=True; these command-wiring tests
        # simulate the host's async dispatch path, so pin the old non-blocking behaviour.
        if name == "hive_scope" and payload.get("action") == "launch":
            payload.setdefault("wait", False)
        self.tool_calls.append((name, dict(payload), session_id))
        if name in tools.TOOL_HANDLERS:
            return tools.TOOL_HANDLERS[name](payload, session_id=session_id)
        return json.dumps({"ok": False, "error": f"unknown tool {name}"})


@pytest.fixture
def env(tmp_path, monkeypatch):
    home = tmp_path / "hermes-home"
    home.mkdir(parents=True, exist_ok=True)
    ws = tmp_path / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)
    monkeypatch.delenv("HERMES_SWARM_INTERACTION_MODE", raising=False)
    monkeypatch.delenv("SWARM_REMOTE_SSH_HOST", raising=False)
    monkeypatch.chdir(ws)
    loop_driver.reset_runtime_for_start()
    ctx = _Ctx(ws)
    init.register(ctx)
    tools.set_ctx(ctx)
    init._PLUGIN_CTX = ctx
    lw = load("_hooks.live_wiring")
    lw.reset_launch_envelopes_for_tests()
    lw.reset_observed_route_for_tests()
    try:
        yield {"ctx": ctx, "ws": ws, "home": home, "lw": lw}
    finally:
        with contextlib.suppress(Exception):
            loop_driver.shutdown_runtime()
        with contextlib.suppress(Exception):
            loop_driver.reset_runtime_for_start()
        tools.set_ctx(None)
        init._PLUGIN_CTX = None
        lw.reset_launch_envelopes_for_tests()
        lw.reset_observed_route_for_tests()
        with contextlib.suppress(Exception):
            bus.close_pooled(bus.db_path_for_owner(SID))


def _conn(owner: str = SID):
    dbp = bus.db_path_for_owner(owner)
    return dbp, bus.connect(dbp)


def _scopes(owner: str = SID) -> list[dict]:
    dbp, conn = _conn(owner)
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM scopes WHERE owner_session=?", (owner,)).fetchall()]
    finally:
        bus.close_pooled(dbp)


def _write_workflow(ws: Path) -> str:
    """Explicit deterministic workflow: Wave 29.3 keeps this path on the fused launch."""
    wf_dir = ws / ".swarm" / "workflows"
    wf_dir.mkdir(parents=True, exist_ok=True)
    (wf_dir / "w295.yaml").write_text(
        "name: w295\ntitle: Wave 29.5 wiring\ntopology: sequential\nsteps:\n"
        "  - name: build\n    role: coder\n    objective: Build and verify the deliverable\n",
        encoding="utf-8",
    )
    return "--workflow w295.yaml "


# ── 1. launch spend shield + proportional envelope ────────────────────────────


def test_swarm_launch_preflight_spend_shield_and_proportional_envelope(env):
    ctx, lw = env["ctx"], env["lw"]
    wf = _write_workflow(env["ws"])
    handler = commands._make_swarm_launch_handler(ctx)
    with _fake_pricing():
        # The user's actual route is learned from the API hook, never hardcoded.
        init._hooks._on_pre_api_request(session_id=SID, model="fake-model", provider="fake")

        # 1) Cancel at the shield blocks the real /swarm launch (no scope row created).
        ctx.answer = "cancel"
        handler(wf + GOAL, session_key="key-w295a", session_id=SID)
        assert ctx.asks, "preflight_spend_shield must prompt once above confirm_above_usd"
        assert "confirm_above_usd" in ctx.asks[0][0]
        assert _scopes() == [], "cancelled spend shield must not open a scope"
        last_name, last_args, _ = ctx.tool_calls[-1]
        assert last_name == "hive_scope" and last_args.get("action") == "launch"

        # 2) Auto-route allows the launch and applies the proportional envelope.
        lw.reset_launch_envelopes_for_tests()
        tb.reset_preflight_state_for_tests()
        ctx.answer = {"value": "auto_route_fast_local"}
        out = handler(wf + GOAL, session_key="key-w295a", session_id=SID)
        assert "launch" in out.lower(), out
        scopes = _scopes()
        assert len(scopes) == 1, (scopes, out, ctx.tool_calls[-1][1])
        scope = scopes[0]
        budget = json.loads(scope.get("budget_json") or "{}")
        envelope = budget.get("launch_envelope") or {}
        limits = budget.get("limits") or {}
        assert envelope.get("token_envelope", 0) >= 120_000
        assert limits.get("max_tokens") == envelope["token_envelope"]
        assert limits.get("max_uncached_tokens") == envelope["token_envelope"]
        assert scope["max_members"] == envelope["spawn_envelope"] > 0
        assert envelope.get("route") == "fast_local"


# ── 2. close-time hooks + async steward dispatch ─────────────────────────────


def test_swarm_stop_runs_close_time_hooks_and_steward_idle_task(env):
    ctx, ws = env["ctx"], env["ws"]
    # Phase A safety defaults: opt in explicitly to close-time janitor sweep and steward RSI
    # on a git worktree to verify the live wiring end to end.
    ctx.config["auto_janitor_on_close"] = True
    ctx.config["rsi_mode"] = "canary_auto"
    (ws / ".git").mkdir(exist_ok=True)
    wf = _write_workflow(ws)
    handler = commands._make_swarm_launch_handler(ctx)
    env["lw"].reset_observed_route_for_tests()
    with _fake_pricing():
        ctx.answer = {"value": "auto_route_fast_local"}
        handler(wf + GOAL, session_key="key-w295b", session_id=SID)
    scopes = _scopes()
    assert len(scopes) == 1, scopes
    scope_id = scopes[0]["scope_id"]

    # Arrange close-time work: repo litter, a TDD snapshot whose test got modified, a failed
    # step (so the post-close @kaizen trigger fires), and a remote SSH host for the report.
    (ws / "tmp_wave295_probe.txt").write_text("scratch\n", encoding="utf-8")
    (ws / "debug_wave295.log").write_text("debug\n", encoding="utf-8")
    tests_dir = ws / "tests"
    tests_dir.mkdir(parents=True, exist_ok=True)
    test_file = tests_dir / "test_calc.py"
    test_file.write_text("def test_add():\n    assert 1 + 1 == 2\n", encoding="utf-8")
    snapshot = tdd_gate.snapshot_test_files(ws)
    tdd_gate.save_snapshot(ws, snapshot)
    test_file.write_text("def test_add():\n    assert 2 + 2 == 4\n", encoding="utf-8")  # tampered

    dbp, conn = _conn(SID)
    try:
        bus.plan_steps(
            conn,
            scope_id,
            [{"name": "lane-a", "role": "coder", "kind": "lane", "lane_key": "lane-a"}],
            actor_session=SID,
        )
        conn.execute("UPDATE steps SET status='failed', attempt=2 WHERE scope_id=?", (scope_id,))
        conn.commit()
    finally:
        bus.close_pooled(dbp)

    # Real /swarm stop closes the scope through bus.scope_close (live wrapper).
    env["ctx"].answer = "proceed"
    out = handler("stop", session_key="key-w295b", session_id=SID)
    assert out and "stopped" in out.lower() or "closed" in out.lower(), out
    after = _scopes()
    assert after and after[0]["state"] == "closed"

    # repo_janitor: litter moved out of the repo into the restorable archive with a manifest.
    assert not (ws / "tmp_wave295_probe.txt").exists()
    assert not (ws / "debug_wave295.log").exists()
    archive = janitor.archive_root(SID, scope_id, create=False)
    manifest = archive / "manifest.json"
    assert manifest.is_file(), f"no janitor manifest at {manifest}"
    moved = {item["name"] for item in json.loads(manifest.read_text(encoding="utf-8")).get("items", [])}
    assert {"tmp_wave295_probe.txt", "debug_wave295.log"} <= moved

    # .swarm/wiki/: locked pages ensured and INDEX carries the close line.
    index = wiki.resolve_swarm_dir(project_root=ws) / "wiki" / "INDEX.md"
    assert index.is_file(), index
    text = index.read_text(encoding="utf-8")
    assert scope_id in text and "closed" in text.lower()
    for page in ("MAP", "LESSONS", "DECISIONS"):
        assert (index.parent / f"{page}.md").is_file()

    # Post-close @steward dispatch was handed to ctx.register_idle_task (off critical path).
    assert ctx.idle_tasks, "post-close steward dispatch must register an idle task"
    name, fn = ctx.idle_tasks[-1]
    assert name == "hermes-swarm-stewards"
    report = fn()
    assert isinstance(report, dict) and report.get("critical_path_wait_ms") == 0
    assert report.get("woke"), report
    assert report.get("scope_id") == scope_id

    # The persisted close_hooks report records the TDD tamper + SSH report.
    report_path = ws / ".swarm" / "close_hooks" / f"{scope_id}.json"
    assert report_path.is_file(), f"close hooks must write their report at {report_path}"
    body = json.loads(report_path.read_text(encoding="utf-8"))
    assert body["tdd_gate"]["ok"] is False and body["tdd_gate"]["violations"], body["tdd_gate"]
    assert body["repo_janitor"]["swept_count"] >= 2
    assert body["wiki"]["ok"] is True and body["ssh_devbox"]["ok"] is True


# ── 3. POST /artifact/inline-edit mounted on the gateway router ───────────────


def test_artifact_inline_edit_is_mounted_on_gateway_router(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    dbp = tmp_path / "bus.db"
    monkeypatch.setenv("HERMES_SWARM_DB_PATH", str(dbp))
    code = tmp_path / "app.py"
    code.write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    conn = bus.connect(dbp)
    try:
        proj = tmp_path / "proj"
        proj.mkdir()
        bus.scope_open(
            conn,
            root_swarm_id="sw-edit-295",
            owner_session="owner_295",
            tier="B",
            vision_anchor={"goal": "inline edit"},
            scope_id="sw-edit-295",
            loop_spec={"project_root": str(proj), "cwd": str(proj)},
        )
        (proj / "src").mkdir()
        (proj / "src" / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
        art = bus.artifact_add(
            conn, "sw-edit-295", "coder_1", "diff/calc.py.diff", type_value="diff",
            body="def add(a, b):\n    return a - b\n", meta={},
        )
        app = FastAPI()
        app.include_router(plugin_api.router, prefix="/api/plugins/hermes-swarm")
        client = TestClient(authed_app(app))
        resp = client.post(
            "/api/plugins/hermes-swarm/artifact/inline-edit",
            json={
                "viewer": "owner_295",
                "swarm": "sw-edit-295",
                "artifact_id": int(art["id"]),
                "path": "src/calc.py",
                "line": 2,
                "old_text": "    return a - b",
                "new_text": "    return a + b",
            },
        )
        assert resp.status_code == 200, resp.text
        payload = resp.json()
        assert payload["ok"] is True, payload
        assert payload["applied"] == 1 and payload["landed"] is True
        assert "return a + b" in (proj / "src" / "calc.py").read_text(encoding="utf-8")
        assert plugin_api._routes_write.artifact_inline_edit is routes_write.artifact_inline_edit
    finally:
        bus.close_pooled(dbp)


# ── 4. cold-chat discoverability hint ─────────────────────────────────────────


def test_cold_chat_multi_agent_ask_gets_swarm_hint_without_arming(env):
    hook = init._hooks._on_pre_llm_call
    sid = "sess-cold-w295"
    try:
        res = hook(
            session_id=sid,
            platform="cli",
            user_message="Please launch a multi-agent team to build and verify a CLI tool.",
        )
        assert isinstance(res, dict) and "/swarm" in str(res.get("context") or ""), res
        assert not init._rs._is_opted_in_ram(sid) and not init._rs._is_user_armed(sid)
        assert init._rs._resolve_swarm_coords(sid) is None
        # A plain solo message gets no hint.
        plain = hook(session_id="sess-cold-w295-plain", platform="cli", user_message="What does this function do?")
        assert plain is None or "/swarm" not in str(plain.get("context") or "")
        # A slash command is never hinted.
        slash = hook(session_id="sess-cold-w295-slash", platform="cli", user_message="/swarm build a team dashboard")
        assert slash is None or "/swarm" not in str(slash.get("context") or "")
    finally:
        with contextlib.suppress(Exception):
            init._rs._forget_session_bindings(sid)


# ── 5. register(): SSH session env + plugin locale catalogs, no host warning ──


def test_register_wires_ssh_env_and_plugin_locale_catalogs(env, monkeypatch):
    import yaml

    ctx = env["ctx"]
    # Wave 29.5 (28.12): ssh_devbox.install_session_env registered SWARM_SSH_OPTS.
    ssh_names = [names for names, _ in ctx.session_env if "SWARM_SSH_OPTS" in names]
    assert ssh_names, f"SWARM_SSH_OPTS resolver not registered: {ctx.session_env}"
    resolver = [r for names, r in ctx.session_env if "SWARM_SSH_OPTS" in names][-1]
    monkeypatch.setenv("SWARM_REMOTE_SSH_HOST", "devbox.example")
    monkeypatch.setenv("SWARM_REMOTE_SSH_WORKDIR", "/srv/app")
    resolved = resolver(SID)
    assert "SWARM_SSH_OPTS" in resolved and "devbox.example" in resolved["SWARM_REMOTE_SSH_HOST"]

    # Wave 29.5 (28.21): plugin-owned Cockpit catalogs registered through ctx.register_locale.
    surfaces = {(entry["lang"], entry["surface"]) for entry in ctx.locales}
    assert {("en", "core"), ("ar", "core"), ("en", "desktop"), ("ar", "desktop")} <= surfaces
    ar = [e for e in ctx.locales if e["lang"] == "ar"][0]
    assert ar["rtl"] is True and ar["endonym"]
    en_doc = yaml.safe_load((PLUGIN_DIR / "i18n" / "en.yaml").read_text(encoding="utf-8"))
    ar_doc = yaml.safe_load((PLUGIN_DIR / "i18n" / "ar.yaml").read_text(encoding="utf-8"))
    assert "سرب" in ar_doc["swarm"]["cockpit"]["title"] and en_doc["swarm"]["cockpit"]["title"]

    # The host's language-pack validator no longer sees plugin-owned keys in locales/*.yaml.
    try:
        from hermes_cli.plugin_validate_locales import check_language_packs
    except Exception:
        pytest.skip("hermes_cli validate locales not importable on this host")
    manifest = yaml.safe_load((PLUGIN_DIR / "plugin.yaml").read_text(encoding="utf-8"))
    warns: list[str] = []
    adds: list[tuple] = []

    class _Report:
        def add(self, *a):
            adds.append(a)

        def warn(self, *a):
            warns.append(" ".join(str(x) for x in a))

    try:
        check_language_packs(_Report(), manifest, PLUGIN_DIR)
    except Exception as exc:
        pytest.skip(f"host locale validator unavailable on this host: {exc}")
    assert not any("not in the English" in w for w in warns), warns
    assert any("locale en" == a[0] for a in adds) and any("locale ar" == a[0] for a in adds)


# ── 6. dashboard room mode resolves project_root for .swarm cascade ───────────


def test_dashboard_room_mode_resolves_project_root_from_scope(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    dbp = tmp_path / "room.db"
    monkeypatch.setenv("HERMES_SWARM_DB_PATH", str(dbp))
    proj = tmp_path / "room-proj"
    (proj / ".swarm").mkdir(parents=True)
    (proj / ".swarm" / "project.yaml").write_text("interaction_mode: room\n", encoding="utf-8")
    conn = bus.connect(dbp)
    try:
        bus.scope_open(
            conn,
            root_swarm_id="sw-room-295",
            owner_session="owner_room",
            tier="B",
            vision_anchor={"goal": "room"},
            scope_id="sw-room-295",
            loop_spec={"project_root": str(proj), "cwd": str(proj)},
        )
        assert routes_write._interaction_mode({}, conn=conn, scope_id="sw-room-295") == "room"
        # _room_project_root also walks to the root scope when the child carries no loop_spec.
        settings = routes_write.room_settings({"project_root": str(proj)})
        assert settings["interaction_mode"] == "room"
    finally:
        bus.close_pooled(dbp)
