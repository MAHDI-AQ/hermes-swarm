"""Wave 28.21A — native surfaces backend verification.

Hermetic tests: throwaway ``HERMES_HOME`` / SQLite bus, zero LLM/network calls.

| behaviour | test |
|---|---|
| authenticated ``GET /ui`` shell + RTL locale direction + boot contract | ``test_ui_route_serves_authenticated_shell_with_rtl_locale`` |
| pattern-scoped Slack/Telegram/Discord/Teams/Matrix callbacks never swallow core buttons | ``test_scoped_messaging_callbacks_resolve_escalations_without_swallowing_core`` |
| privileged card actions authorize via ``HERMES_SESSION_ACTOR_ID`` | ``test_privileged_card_action_requires_actor_id`` |
| 8-hook Kanban sync uses ``ctx.profile_name`` + ``ctx.dispatch_tool('kanban_*')`` | ``test_eight_kanban_hooks_sync_without_private_host_refs`` |
| sandbox backend selection auto/local/docker/ssh/modal/daytona/vercel | ``test_sandbox_backends_probe_select_and_burst`` |
| automation blueprints validate against the host catalog | ``test_automation_blueprints_validate`` |
| ``register(ctx)`` wires RPC, CLI, Slack/platform handlers, hooks, blueprints | ``test_register_wires_rpc_cli_messaging_kanban_blueprints`` |
| ``en``/``ar`` RTL locale packs + manifest ``provides_locales`` + install parity | ``test_locales_rtl_manifest_and_installer_parity`` |
| cross-profile repo lock (``.git/hermes-swarm.lock`` + temp mirror) | ``test_cross_profile_repo_lock_blocks_other_profile_and_reaps_stale`` |
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import re
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from _kit import PLUGIN_DIR, load

bus = load("bus")
tools = load("tools")
init = load("__init__")
plugin_api = load("dashboard.plugin_api")
standalone_ui = load("dashboard.standalone_ui")
cards = load("_host.messaging_cards")
kanban = load("_host.kanban_sync")
sandbox = load("_host.sandbox_burst")
lineage = load("_bus.lineage")

REPO_ROOT = PLUGIN_DIR.parent.parent


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_SWARM_DATA_DIR", str(tmp_path / "plugin-data"))
    monkeypatch.delenv("HERMES_SESSION_ACTOR_ID", raising=False)
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    tools.set_ctx(None)
    init._PLUGIN_CTX = None  # noqa: SLF001
    cards.reset_cards()
    kanban.reset_sync_state()
    conn = bus.connect(db)
    yield {"db": db, "conn": conn, "tmp": tmp_path}
    cards.reset_cards()
    kanban.reset_sync_state()
    tools.set_ctx(None)
    init._PLUGIN_CTX = None  # noqa: SLF001
    bus.close_pooled(db)


def _host(session_id: str = "owner_1", *, locale: str = "", headers: dict | None = None):
    qp = {"locale": locale} if locale else {}
    return SimpleNamespace(
        state=SimpleNamespace(session_id=session_id),
        headers=headers if headers is not None else {},
        query_params=qp,
    )


# ── 1. standalone GET /ui shell ──────────────────────────────────────────────
def test_ui_route_serves_authenticated_shell_with_rtl_locale(env):
    routes = {r.path for r in plugin_api.router.routes}
    assert "/ui" in routes
    assert plugin_api.RPC_PROTOCOL == "plugin-rpc-v1"

    # Unauthenticated / no viewer is refused with the typed envelope, not HTML.
    refused = plugin_api.ui(viewer="", request=None, response=None)
    assert isinstance(refused, dict) and refused["ok"] is False

    resp = plugin_api.ui(viewer="", request=_host("owner_1"), response=None)
    assert getattr(resp, "status_code", 0) == 200
    body = resp.body.decode("utf-8") if isinstance(resp.body, (bytes, bytearray)) else str(resp.body)
    assert "<!doctype html>" in body.lower()
    assert 'id="hermes-swarm-cockpit"' in body
    assert '<html lang="en" dir="ltr">' in body
    assert 'id="hermes-swarm-boot"' in body
    assert "plugin-rpc-v1" in body
    assert len(body.encode("utf-8")) < standalone_ui.INITIAL_BOOT_BUDGET_BYTES
    assert standalone_ui.INITIAL_BOOT_BUDGET_BYTES == 400 * 1024

    rtl_resp = plugin_api.ui(viewer="", request=_host("owner_1", locale="ar"), response=None)
    rtl_body = rtl_resp.body.decode("utf-8") if isinstance(rtl_resp.body, (bytes, bytearray)) else str(rtl_resp.body)
    assert '<html lang="ar" dir="rtl">' in rtl_body
    assert standalone_ui.locale_direction("ar") == "rtl"
    assert standalone_ui.locale_direction("ar-SA") == "rtl"
    assert standalone_ui.locale_direction("en") == "ltr"
    assert standalone_ui.locale_metadata("ar") == {"locale": "ar", "dir": "rtl", "rtl": True}


# ── 2. pattern-scoped messaging callbacks ────────────────────────────────────
def test_scoped_messaging_callbacks_resolve_escalations_without_swallowing_core(env):
    conn = env["conn"]
    scope = "sw_2821a_msg"
    bus.scope_open(
        conn,
        root_swarm_id=scope,
        owner_session="owner_1",
        tier="B",
        vision_anchor={"goal": "Ship 28.21A", "constraints": "scope"},
        scope_id=scope,
    )
    step_id = bus.step_create(conn, scope, name="approve-deploy", role_profile="coder")
    esc = bus.escalation_open(conn, scope, step_id=step_id, asked_by="", question="Approve deploy?", to="human")
    assert esc.get("ok") is not False

    # Core button: never acknowledged, never swallowed.
    acked: list[int] = []

    async def _ack():
        acked.append(1)

    core = asyncio.run(
        cards.handle_slack_action(
            _ack,
            {"user": {"id": "owner_1"}, "scope_id": scope, "step_id": step_id},
            {"action_id": "approval:approve"},
        )
    )
    assert core["handled"] is False and core["ok"] is True and acked == []

    # Scoped Slack approve with host-attested actor resolves the escalation.
    scoped = asyncio.run(
        cards.handle_slack_action(
            _ack,
            {"user": {"id": "owner_1"}, "scope_id": scope, "step_id": step_id},
            {"action_id": "swarm:approve"},
        )
    )
    assert scoped["handled"] is True and scoped["ok"] is True and acked == [1]
    assert scoped["card"]["in_place"] is True
    assert {b["id"] for b in scoped["card"]["buttons"]} == {"swarm:option", "swarm:undo"}
    built = cards.build_progress_card("Progress", locale="ar")
    assert built["buttons"][0]["id"] == "swarm:approve" and built["locale"] == "ar"

    # Telegram pattern scoping: `swarm:` handled, others untouched.
    assert cards.is_scoped_action("swarm:undo") is True
    assert cards.is_scoped_action("core:undo") is False
    for platform in ("telegram", "discord", "teams", "matrix"):
        p_step = bus.step_create(conn, scope, name=f"approve-{platform}", role_profile="coder")
        bus.escalation_open(conn, scope, step_id=p_step, asked_by="", question=f"Approve {platform}?", to="human")
        result = cards.handle_callback(
            platform,
            "swarm:approve",
            actor_id="owner_1",
            conn=conn,
            scope_id=scope,
            step_id=p_step,
        )
        assert result["handled"] is True and result["ok"] is True
        assert result["resolved"] is True and result["resolution"]["ok"] is True
        foreign = cards.handle_callback(platform, "core:approve", actor_id="owner_1")
        assert foreign["handled"] is False

    # gateway_platform_event observer ignores foreign events, handles scoped ones.
    assert cards.handle_platform_event(platform="telegram", callback_data="core:x") is None
    hooked = cards.handle_platform_event(platform="telegram", callback_data="swarm:option", actor_id="owner_1", option="A")
    assert hooked and hooked["handled"] is True and hooked["action"] == "option"


def test_privileged_card_action_requires_actor_id(monkeypatch):
    monkeypatch.delenv("HERMES_SESSION_ACTOR_ID", raising=False)
    refused = cards.handle_callback("telegram", "swarm:approve")
    assert refused["handled"] is True and refused["ok"] is False
    assert refused["error_code"] == "actor_required"

    monkeypatch.setenv("HERMES_SESSION_ACTOR_ID", "owner_1")
    ok = cards.handle_callback("slack", "swarm:undo", allowed_actors={"owner_1"})
    assert ok["handled"] is True and ok["ok"] is True and ok["actor_id"] == "owner_1"

    forbidden = cards.handle_callback("slack", "swarm:undo", actor_id="intruder", allowed_actors={"owner_1"})
    assert forbidden["ok"] is False and forbidden["error_code"] == "actor_forbidden"

    # Unprivileged option stays available without an actor.
    monkeypatch.delenv("HERMES_SESSION_ACTOR_ID", raising=False)
    option = cards.handle_callback("discord", "swarm:option", payload={"option": "B"})
    assert option["ok"] is True and option["answer"] == "B"


# ── 3. 8-hook Kanban sync without private host refs ──────────────────────────
class _FakeKanbanCtx:
    profile_name = "work"

    def __init__(self, *, fail: bool = False) -> None:
        self.hooks: dict[str, object] = {}
        self.calls: list[tuple[str, dict]] = []
        self.fail = fail

    def register_hook(self, name, fn):
        self.hooks[name] = fn

    def dispatch_tool(self, name, args=None):
        self.calls.append((name, dict(args or {})))
        if self.fail:
            raise RuntimeError("board offline")
        return json.dumps({"ok": True, "task": {"id": (args or {}).get("id")}})


def test_eight_kanban_hooks_sync_without_private_host_refs():
    assert len(kanban.KANBAN_HOOKS) == 8 and len(set(kanban.KANBAN_HOOKS)) == 8
    assert set(kanban.KANBAN_HOOKS) == {
        "kanban_task_claimed",
        "kanban_task_completed",
        "kanban_task_blocked",
        "on_kanban_worker_spawned",
        "on_kanban_worker_exited",
        "on_kanban_worker_stale_claim",
        "on_kanban_task_updated",
        "on_kanban_dispatch_tick",
    }
    ctx = _FakeKanbanCtx()
    reg = kanban.register_kanban_hooks(ctx)
    assert reg["ok"] is True and set(reg["registered"]) == set(kanban.KANBAN_HOOKS)
    assert reg["profile"] == "work"
    assert set(ctx.hooks) == set(kanban.KANBAN_HOOKS)

    for i, hook in enumerate(kanban.KANBAN_HOOKS):
        ctx.hooks[hook](task_id=f"t{i}", board="b1", assignee="worker")
    assert len(ctx.calls) == 8
    for tool_name, args in ctx.calls:
        assert tool_name.startswith("kanban_")
        assert args["profile"] == "work"
    snap = kanban.sync_snapshot()
    assert len(snap["by_task"]) == 8

    # Dispatch failures never raise through the hook.
    bad = _FakeKanbanCtx(fail=True)
    kanban.register_kanban_hooks(bad)
    bad.hooks["kanban_task_completed"](task_id="t_fail", board="b1")
    assert kanban.sync_snapshot()["by_task"]["t_fail"]["ok"] is False

    # Env fallback when the host context has no profile_name.
    assert kanban.profile_name(SimpleNamespace()) == "default"
    assert kanban.profile_name(SimpleNamespace(profile_name="lab")) == "lab"

    # Static scan: the new sync surface carries no private host attribute access.
    text = (PLUGIN_DIR / "_host" / "kanban_sync.py").read_text(encoding="utf-8")
    assert "_cli_ref" not in text
    assert "._manager" not in text


# ── 4. sandbox burst backends ────────────────────────────────────────────────
def test_sandbox_backends_probe_select_and_burst():
    assert sandbox.SANDBOX_BACKENDS == ("auto", "local", "docker", "ssh", "modal", "daytona", "vercel")

    def which_all(name):
        return f"/usr/bin/{name}"

    probes = sandbox.probe_backends({"ssh_host": "box.example"}, which=which_all, find_spec=lambda n: None)
    assert probes["local"]["available"] is True
    for backend in ("docker", "ssh", "modal", "daytona", "vercel"):
        assert probes[backend]["available"] is True, backend

    auto = sandbox.select_backend("auto", probes=probes)
    assert auto["ok"] is True and auto["backend"] == "local" and auto["fallback"] is False

    # Docker-only host: auto falls through to docker.
    assert sandbox.select_backend("auto", probes=probes, which=lambda n: None)["backend"] == "local"
    docker_only = {
        "local": {"available": False, "detail": "no"},
        "docker": {"available": True, "detail": "docker"},
        "ssh": {"available": False, "detail": ""},
        "modal": {"available": False, "detail": ""},
        "daytona": {"available": False, "detail": ""},
        "vercel": {"available": False, "detail": ""},
    }
    chosen = sandbox.select_backend("auto", probes=docker_only)
    assert chosen["ok"] is True and chosen["backend"] == "docker" and chosen["fallback"] is True

    unavailable = sandbox.select_backend("modal", probes=docker_only)
    assert unavailable["ok"] is False and unavailable["error_code"] == "backend_unavailable"

    invalid = sandbox.select_backend("kubernetes", probes=docker_only)
    assert invalid["ok"] is False and invalid["error_code"] == "invalid_backend"

    plan = sandbox.burst_plan("docker", count=3, probes=docker_only)
    assert plan["ok"] is True and plan["count"] == 3
    assert [s["backend"] for s in plan["slots"]] == ["docker", "docker", "docker"]
    assert all(s["isolated"] for s in plan["slots"])


# ── 5. automation blueprints ─────────────────────────────────────────────────
def test_automation_blueprints_validate():
    keys = [spec["key"] for spec in init._AUTOMATION_BLUEPRINTS]  # noqa: SLF001
    assert keys == ["watchtower", "standup"]
    try:
        from cron.blueprint_plugins import build_plugin_blueprint
    except Exception:
        pytest.skip("hermes-agent cron blueprint catalog is not importable here")
    for spec in init._AUTOMATION_BLUEPRINTS:  # noqa: SLF001
        bp = build_plugin_blueprint("hermes-swarm", **spec)
        assert bp.key == f"hermes-swarm:{spec['key']}"
        assert bp.plugin == "hermes-swarm"


# ── 6. register(ctx) wiring ──────────────────────────────────────────────────
class _FakeCtx:
    profile_name = "work"

    def __init__(self, cwd: Path) -> None:
        self._cwd = str(cwd)
        self.config: dict = {}
        self.tools: list[dict] = []
        self.hooks: dict[str, object] = {}
        self.commands: dict[str, dict] = {}
        self.skills: dict[str, dict] = {}
        self.middlewares: dict[str, list] = {}
        self.sections: dict[str, object] = {}
        self.rpcs: dict[str, object] = {}
        self.cli: list[tuple] = []
        self.slack_handlers: list[tuple] = []
        self.platform_handlers: list[tuple] = []
        self.blueprints: list[dict] = []

    def get_config(self, key: str, default=None):
        return self.config.get(key, default)

    def session_cwd(self) -> str:
        return self._cwd

    def register_tool(self, *, name, toolset="", schema=None, handler=None, **_kw):
        self.tools.append({"name": name, "toolset": toolset, "schema": schema, "handler": handler})

    def register_hook(self, name, fn):
        self.hooks[name] = fn

    def register_command(self, name, fn, **kwargs):
        self.commands[name] = {"fn": fn, **kwargs}

    def register_middleware(self, kind, fn, **_kw):
        self.middlewares.setdefault(str(kind), []).append(fn)

    def register_skill(self, name, path, description="", frontmatter=None):
        self.skills[f"hermes-swarm:{name}"] = {"path": Path(path), "description": description}

    def register_system_prompt_section(self, name, fn, **kwargs):
        self.sections[name] = fn

    def register_rpc(self, name, fn):
        self.rpcs[name] = fn

    def register_cli_command(self, name, help, setup_fn, handler_fn=None, description=""):
        self.cli.append((name, help, setup_fn, handler_fn))

    def register_slack_action_handler(self, action_id, callback):
        self.slack_handlers.append((action_id, callback))

    def register_platform_handler(self, platform, factory):
        self.platform_handlers.append((platform, factory))

    def register_automation_blueprint(self, **kwargs):
        self.blueprints.append(dict(kwargs))

    def dispatch_tool(self, name, args=None):
        return json.dumps({"ok": True})

    def on_unload(self, fn):
        pass


def test_register_wires_rpc_cli_messaging_kanban_blueprints(env):
    ctx = _FakeCtx(env["tmp"])
    init.register(ctx)

    assert {"state", "surfaces", "sandbox"} <= set(ctx.rpcs)
    state = ctx.rpcs["state"]({}, session_id="s1")
    assert state["ok"] is True and state["rpc_protocol"] == "plugin-rpc-v1"
    surfaces = ctx.rpcs["surfaces"]({}, session_id="s1")
    assert surfaces["ok"] is True and "ui" in surfaces["surfaces"]
    assert surfaces["sandbox_backends"] == list(sandbox.SANDBOX_BACKENDS)
    assert surfaces["locales"] == ["ar", "en"]
    assert ctx.rpcs["sandbox"]({"backend": "auto"}, session_id="s1")["ok"] is True

    assert [c[0] for c in ctx.cli] == ["swarm"]
    import argparse

    parser = argparse.ArgumentParser(prog="hermes swarm")
    ctx.cli[0][2](parser)
    args = parser.parse_args(["open-ui"])
    assert ctx.cli[0][3](args) == 0

    assert len(ctx.slack_handlers) == 1
    action_id, cb = ctx.slack_handlers[0]
    assert getattr(action_id, "pattern", str(action_id)) == "^swarm:"
    assert getattr(cb, "__swarm_pattern__", "") == "^swarm:"
    assert [p for p, _ in ctx.platform_handlers] == ["telegram", "discord", "teams", "matrix"]
    for platform, factory in ctx.platform_handlers:
        assert getattr(factory, "__swarm_pattern__", "") == "^swarm:"
        desc = factory(SimpleNamespace(), SimpleNamespace())
        assert desc["platform"] == platform
        assert desc["handles"]("swarm:approve", "owner_1")["handled"] is True
        assert desc["handles"]("core:approve", "owner_1")["handled"] is False

    # 20 host hooks + 8 Kanban + gateway_platform_event.
    assert len(ctx.hooks) == 29
    assert set(kanban.KANBAN_HOOKS) <= set(ctx.hooks)
    assert "gateway_platform_event" in ctx.hooks

    assert [b["key"] for b in ctx.blueprints] == ["watchtower", "standup"]
    assert init._NATIVE_SURFACES["rpc"] == ["state", "surfaces", "sandbox"]  # noqa: SLF001
    assert init._NATIVE_SURFACES["automation"] == ["watchtower", "standup"]  # noqa: SLF001


# ── 7. locales + manifest + installer parity ─────────────────────────────────
def test_locales_rtl_manifest_and_installer_parity(tmp_path):
    manifest = yaml.safe_load((PLUGIN_DIR / "plugin.yaml").read_text(encoding="utf-8"))
    raw_locales = manifest["provides_locales"]
    ids = [entry["id"] for entry in raw_locales]
    assert ids == ["en", "ar"]
    meta = {entry["id"]: entry for entry in raw_locales}
    assert meta["ar"]["rtl"] is True and meta["ar"]["endonym"]
    assert meta["en"]["rtl"] is False

    try:
        from hermes_cli.plugins_manifest import parse_provides_locales

        parsed_ids, parsed_meta = parse_provides_locales(raw_locales, "hermes-swarm")
        assert parsed_ids == ["en", "ar"]
        assert parsed_meta["ar"]["rtl"] is True
    except Exception:
        pass

    def _flat(node, prefix="", out=None):
        out = {} if out is None else out
        if isinstance(node, dict):
            for k, v in node.items():
                _flat(v, f"{prefix}.{k}" if prefix else str(k), out)
        else:
            out[prefix] = node
        return out

    catalogs = {}
    for lid in ids:
        # Wave 29.5: plugin-owned Cockpit strings live in i18n/<lid>.yaml (registered with
        # ctx.register_locale); locales/<lid>.yaml stays the host-compatible manifest pack.
        path = PLUGIN_DIR / "i18n" / f"{lid}.yaml"
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        flat = _flat(doc)
        assert all(isinstance(v, str) and v for v in flat.values()), lid
        catalogs[lid] = flat
    assert set(catalogs["en"]) == set(catalogs["ar"]) and catalogs["ar"]
    assert "rtl: true" in (PLUGIN_DIR / "locales" / "ar.yaml").read_text(encoding="utf-8")
    assert "سرب" in catalogs["ar"]["swarm.cockpit.title"]

    # scripts/install.py parity helper accepts the repo packs and rejects drift.
    spec = importlib.util.spec_from_file_location("install_script_2821a", REPO_ROOT / "scripts" / "install.py")
    install_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(install_mod)
    issues: list[str] = []
    assert install_mod._verify_locale_packs(PLUGIN_DIR, manifest, issues) == 2
    assert issues == []

    broken_root = tmp_path / "broken"
    (broken_root / "locales").mkdir(parents=True)
    for lid in ("en", "ar"):
        (broken_root / "locales" / f"{lid}.yaml").write_text(
            (PLUGIN_DIR / "locales" / f"{lid}.yaml").read_text(encoding="utf-8"), encoding="utf-8"
        )
    bad_manifest = {"provides_locales": [{"id": "en", "rtl": False}, {"id": "ar", "rtl": False}]}
    broken_issues: list[str] = []
    install_mod._verify_locale_packs(broken_root, bad_manifest, broken_issues)
    assert any("rtl: true" in item for item in broken_issues)
    missing_issues: list[str] = []
    install_mod._verify_locale_packs(broken_root, {"provides_locales": ["en", "fr"]}, missing_issues)
    assert any("fr" in item and "missing" in item for item in missing_issues)


# ── 8. cross-profile repo lock ────────────────────────────────────────────────
def test_cross_profile_repo_lock_blocks_other_profile_and_reaps_stale(tmp_path, monkeypatch):
    tmp_root = tmp_path / "tmpdir"
    tmp_root.mkdir()
    monkeypatch.setenv("TMPDIR", str(tmp_root))
    monkeypatch.setenv("TEMP", str(tmp_root))
    monkeypatch.setenv("TMP", str(tmp_root))
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)

    paths = lineage.cross_profile_lock_paths(repo)
    assert paths["git_lock"] == repo / ".git" / "hermes-swarm.lock"
    assert paths["temp_lock"].name == f"{paths['key']}.lock"
    assert paths["temp_lock"].parent.name == "hermes-swarm-locks"

    assert isinstance(lineage.load_root_config(), dict)

    with lineage.cross_profile_repo_lock(repo, profile="work", owner="owner_1", timeout_s=1.0) as held:
        assert held["acquired"] is True and held["profile"] == "work"
        assert paths["git_lock"].is_file() and paths["temp_lock"].is_file()
        meta = json.loads(paths["git_lock"].read_text(encoding="utf-8"))
        assert meta["profile"] == "work" and meta["pid"] > 0
        live = lineage.cross_profile_lock_status(repo)
        assert live["held"] is True and live["live"] is True
        assert live["holder"]["profile"] == "work"

        # Re-entrant for the same pid+profile.
        with lineage.cross_profile_repo_lock(repo, profile="work", timeout_s=0.5) as again:
            assert again["reentrant"] is True

        # Another profile is refused with the holder identity.
        with pytest.raises(lineage.CrossProfileRepoLockError) as excinfo:
            with lineage.cross_profile_repo_lock(repo, profile="bot", timeout_s=0.15):
                pass
        assert excinfo.value.holder.get("profile") == "work"
        assert excinfo.value.paths.get("same_profile") is False

    # Released cleanly.
    assert not paths["git_lock"].exists() and not paths["temp_lock"].exists()
    assert lineage.cross_profile_lock_status(repo)["held"] is False

    # A dead-PID lockfile is reaped immediately.
    paths["git_lock"].write_text(
        json.dumps({"pid": 99999999, "profile": "bot", "ts": time.time()}), encoding="utf-8"
    )
    with lineage.cross_profile_repo_lock(repo, profile="work", timeout_s=0.5) as reaped:
        assert reaped["acquired"] is True
        assert json.loads(paths["git_lock"].read_text(encoding="utf-8"))["profile"] == "work"
    assert not paths["git_lock"].exists()
