"""v25 core residuals: forced-close reporting, HEAD on read routes, children_max source.

Closes the three P3/info residuals recorded in ``docs/v25/findings/reverify3-core.json``:

| id | boundary |
|---|---|
| CORE-01 | a forced close over a failed (non-skipped) writer names the blocking step + reasons, and the preceding ``verification_gate`` refusal carries ``blocking_steps`` |
| CORE-02 | safe read routes answer HEAD; OPTIONS stays a typed ``method_not_allowed`` envelope |
| CORE-03 | ``children_max`` advertised by ``limits()`` equals the value the leaf semaphore enforces (config is the single source; spawn republishes it) |
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest

from _kit import authed_app, load

init = load("__init__")
bus = load("bus")
tools = load("tools")
loop_driver = load("loop_driver")
watchdog = load("watchdog")

PREFIX = "/api/plugins/hermes-swarm"
_SESSIONS = ("core_pri", "core_coord", "core_worker", "core_ver")


class _Ctx:
    """Minimal PluginContext stand-in: registers handlers and fakes wakes/spawns."""

    def __init__(self, cwd: Path | None = None) -> None:
        self._cwd = str(cwd or "")
        self.tools: list[dict] = []
        self.hooks: dict[str, object] = {}
        self.commands: dict[str, dict] = {}
        self.skills: dict[str, object] = {}
        self.prompt_sections: dict[str, object] = {}
        self.injected: list[tuple[str, str]] = []
        self.config: dict[str, Any] = {"claims_enforce": "refuse"}
        self._seq = 0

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
        return json.dumps({"ok": True, "subagent_id": f"sa-core-{self._seq}"})


@pytest.fixture()
def core_env(tmp_path, monkeypatch):
    home = tmp_path / "hermes_home"
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.delenv("HERMES_SWARM_DB", raising=False)
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)
    monkeypatch.delenv("HERMES_SWARM_BUS_DB", raising=False)

    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    monkeypatch.setattr(init, "_db_path", lambda: db)

    loop_driver.reset_runtime_for_start()
    watchdog.reset_state_for_tests()
    # Deterministic leaf semaphore: no leftover AIMD tightening from an earlier test.
    loop_driver._AIMD_STATE.update({"limit": 0, "cooldown_until": 0.0, "consecutive_429": 0, "consecutive_ok": 0})
    ws = tmp_path / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    ctx = _Ctx(cwd=ws)
    init.register(ctx)
    tools.set_ctx(ctx)
    watchdog.set_plugin_ctx(ctx)
    for sess in _SESSIONS:
        init.mark_swarm_opt_in(sess)
    conn = bus.connect(db)
    try:
        yield {"db": db, "conn": conn, "ctx": ctx, "ws": ws}
    finally:
        bus.set_limits(spawn_depth=0)
        watchdog.stop(timeout_s=1.0)
        watchdog.reset_state_for_tests()
        loop_driver.shutdown_runtime()
        loop_driver.reset_runtime_for_start()
        tools.set_ctx(None)
        watchdog.set_plugin_ctx(None)
        init._PLUGIN_CTX = None  # noqa: SLF001
        bus.close_pooled(db)


def _open_root(conn, scope_id: str, owner: str = "core_pri") -> None:
    bus.scope_open(conn, root_swarm_id=scope_id, scope_id=scope_id, owner_session=owner, tier="B", vision_anchor=scope_id)


def _writer_step(conn, scope_id: str, *, session: str, name: str) -> int:
    bus.roster_upsert(conn, scope_id, session, role_name=name, role_profile="coder", parent_session="core_coord")
    step_id = bus.step_create(conn, scope_id, name=name, role_profile="coder", lane_key=name)
    bus.step_claim_cas(conn, scope_id, session, role_name=name, lane_key=name, step_id=step_id)
    bus.artifact_add(conn, scope_id, session, f"{name}.diff", type_value="delta", body="diff --git", step_id=step_id, attempt=1)
    bus.evidence_record(conn, scope_id, step_id, 1, session, "pytest -q", 0, git_tree_sha="")
    bus.step_submit(conn, scope_id, step_id, session, "done", summary=f"{name} implemented",
                    files_changed=[f"src/{name}.py"], git_tree_sha="")
    return step_id


def _judge_step(conn, scope_id: str, *, session: str = "core_ver", name: str = "qa") -> int:
    bus.roster_upsert(conn, scope_id, session, role_name=name, role_profile="verifier", parent_session="core_coord")
    step_id = bus.step_create(conn, scope_id, name=name, role_profile="verifier", lane_key=name)
    bus.step_claim_cas(conn, scope_id, session, role_name=name, lane_key=name, step_id=step_id)
    conn.execute("UPDATE steps SET status='done', ended_ts=? WHERE scope_id=? AND step_id=?", (time.time(), scope_id, step_id))
    conn.commit()
    return step_id


def _park_roster(conn, scope_id: str) -> None:
    conn.execute("UPDATE roster SET state='waiting' WHERE scope_id=?", (scope_id,))
    conn.commit()


def _close(session: str, scope_id: str, **extra: Any) -> dict:
    payload = {"action": "close", "scope_id": scope_id, "summary": "closing", **extra}
    return json.loads(tools.hive_scope(payload, session_id=session))


# ---------------------------------------------------------------------------
# CORE-01: a forced close names the failed (non-skipped) writer and why
# ---------------------------------------------------------------------------
def test_forced_close_over_failed_writer_names_blocking_step(core_env):
    conn = core_env["conn"]
    root = "sw-core-01"
    _open_root(conn, root)
    step_id = _writer_step(conn, root, session="core_worker", name="api")
    _judge_step(conn, root)
    # An independent judge FAILs the writer: it is now a failed step, not a skipped one.
    bus.verdict_record(conn, root, step_id, 1, "core_ver", "FAIL", "api is broken")
    assert str(conn.execute("SELECT status FROM steps WHERE scope_id=? AND step_id=?", (root, step_id)).fetchone()["status"]) == "failed"
    _park_roster(conn, root)

    refused = _close("core_pri", root)
    assert refused["ok"] is False and refused.get("error_code") == "verification_gate", refused
    refused_ids = {int(b.get("step_id") or 0) for b in (refused.get("blocking_steps") or [])}
    assert step_id in refused_ids, refused
    refused_block = next(b for b in refused["blocking_steps"] if int(b["step_id"]) == step_id)
    assert refused_block.get("status") == "failed", refused_block
    assert refused_block.get("reasons"), refused_block
    assert refused.get("scope_id") == root, refused

    forced = _close("core_pri", root, force=True)
    assert forced["ok"] is True and forced["closed"] is True, forced
    assert forced["verified"] is False and forced.get("forced") is True, forced
    # A failed writer never becomes a "skipped writer" claim: it is reported as blocking work.
    assert "skipped_writers" not in forced, forced
    forced_ids = {int(b.get("step_id") or 0) for b in (forced.get("blocking_steps") or [])}
    assert step_id in forced_ids, forced
    forced_block = next(b for b in forced["blocking_steps"] if int(b["step_id"]) == step_id)
    assert forced_block.get("name") == "api", forced_block
    assert forced_block.get("status") == "failed", forced_block
    assert any("failed" in str(r).lower() for r in forced_block.get("reasons") or []), forced_block
    assert forced.get("blocking_step_ids") == [step_id], forced
    assert str(conn.execute("SELECT state FROM scopes WHERE scope_id=?", (root,)).fetchone()["state"]) == "closed"
    assert str(conn.execute("SELECT closed_by FROM scopes WHERE scope_id=?", (root,)).fetchone()["closed_by"]) == "forced"


def test_forced_close_without_blockers_stays_clean(core_env):
    conn = core_env["conn"]
    root = "sw-core-01b"
    _open_root(conn, root)
    step_id = _writer_step(conn, root, session="core_worker", name="api")
    _judge_step(conn, root)
    bus.verdict_record(conn, root, step_id, 1, "core_ver", "PASS", "api verified independently")
    _park_roster(conn, root)

    out = _close("core_pri", root)
    assert out["ok"] is True and out["verified"] is True, out
    assert "blocking_steps" not in out and "skipped_writers" not in out, out
    assert out.get("forced") is not True, out


# ---------------------------------------------------------------------------
# CORE-02: HEAD is supported on safe read routes; OPTIONS stays typed 405
# ---------------------------------------------------------------------------
@pytest.fixture()
def api_client(core_env):
    from fastapi import FastAPI
    from starlette.testclient import TestClient

    api = load("dashboard.plugin_api")
    app = FastAPI()
    app.include_router(api.router, prefix=PREFIX)
    with TestClient(authed_app(app), raise_server_exceptions=False) as client:
        yield client


def test_head_on_state_matches_get(api_client, core_env):
    conn = core_env["conn"]
    root = "sw-core-02"
    _open_root(conn, root)

    got = api_client.get(f"{PREFIX}/state", params={"viewer": "core_pri", "swarm": root})
    assert got.status_code == 200 and got.json().get("ok") is True, got.text

    head = api_client.head(f"{PREFIX}/state", params={"viewer": "core_pri", "swarm": root})
    assert head.status_code == 200, head.text
    assert "json" in head.headers.get("content-type", ""), dict(head.headers)


def test_head_on_audit_and_brief_are_supported(api_client, core_env):
    conn = core_env["conn"]
    root = "sw-core-02b"
    _open_root(conn, root)
    for path in ("/audit/verify", "/brief"):
        resp = api_client.head(f"{PREFIX}{path}", params={"viewer": "core_pri", "swarm": root})
        assert resp.status_code == 200, (path, resp.status_code, resp.text)


def test_options_on_state_stays_typed_405(api_client):
    resp = api_client.options(f"{PREFIX}/state", params={"viewer": "core_pri"})
    assert resp.status_code == 405, resp.text
    body = resp.json()
    assert body["ok"] is False and body["error_code"] == "method_not_allowed", body
    assert body["http_status"] == 405, body
    assert {"GET", "HEAD"} <= set(body["allowed_methods"]), body
    allow = resp.headers.get("allow", "")
    assert "GET" in allow and "HEAD" in allow, dict(resp.headers)
    assert "detail" not in body, body


def test_events_stream_route_does_not_advertise_head(api_client):
    resp = api_client.head(f"{PREFIX}/events", params={"viewer": "core_pri"})
    assert resp.status_code == 405, resp.text
    # HEAD responses carry no body, so the typed envelope is visible through the Allow header.
    allow = resp.headers.get("allow", "")
    assert "GET" in allow and "HEAD" not in allow, dict(resp.headers)
    assert "detail" not in resp.text.lower()


# ---------------------------------------------------------------------------
# CORE-03: advertised children_max and the semaphore follow one source
# ---------------------------------------------------------------------------
def test_children_max_advertised_value_follows_enforced_semaphore(core_env):
    conn = core_env["conn"]
    ctx = core_env["ctx"]
    root = "sw-core-03"
    _open_root(conn, root)
    bus.roster_upsert(conn, root, "core_coord", role_name="coordinator", role_profile="coordinator", parent_session="core_pri")

    # Drift the advertised number away from the configured source on purpose.
    ctx.config["max_concurrent_children"] = 3
    bus.set_limits(children_max=9, source="config")
    assert bus.limits()["children_max"] == 9

    out = json.loads(tools.hive_spawn(
        {"scope_id": root, "workers": [{"role": "coder", "name": "w1", "brief": "do the work"}]},
        session_id="core_coord",
    ))
    assert out.get("ok") is True, out

    lim = bus.limits()
    semaphore_cap = loop_driver._max_concurrent_children_cap(ctx)
    assert semaphore_cap == 3, semaphore_cap
    assert lim["children_max"] == 3, lim
    assert lim["children_concurrency_max"] == lim["children_max"] == 3, lim
    assert lim["source"] == "config", lim
    # What the leaf semaphore actually acquires is derived from the same number.
    assert loop_driver._effective_leaf_concurrency_cap(ctx) == 3


def test_children_max_is_unlimited_when_config_is_zero(core_env):
    conn = core_env["conn"]
    ctx = core_env["ctx"]
    root = "sw-core-03b"
    _open_root(conn, root)
    bus.roster_upsert(conn, root, "core_coord", role_name="coordinator", role_profile="coordinator", parent_session="core_pri")
    ctx.config["max_concurrent_children"] = 0
    bus.set_limits(children_max=7, source="config")

    out = json.loads(tools.hive_spawn(
        {"scope_id": root, "workers": [{"role": "coder", "name": "w1", "brief": "work"}]},
        session_id="core_coord",
    ))
    assert out.get("ok") is True, out
    assert bus.limits()["children_max"] == 0 == loop_driver._max_concurrent_children_cap(ctx)
    assert loop_driver._effective_leaf_concurrency_cap(ctx) == 0
