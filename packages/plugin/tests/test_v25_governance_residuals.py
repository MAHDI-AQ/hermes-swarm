"""v25 governance/API residuals: force-close payload, skip honesty, limits, stuck closing, 405.

Each case closes one residual recorded in ``docs/v25/findings/reverify2-governance.json``
(GOV-02 / R2 / R3 / R4) or ``reverify2-api.json`` (API-06 405):

| id | boundary |
|---|---|
| RES-01 | ``hive_scope(close, force=true)`` names ``skipped_writers`` + ``closed_by`` and stays ``verified=false`` |
| RES-02 | ``hive_task(skip)`` on a done step reports a no-op (``status='done'``, ``changed=false``), never ``'skipped'`` |
| RES-03 | ``limits()`` advertises ``children_max`` as a *concurrency* cap, not an unenforced child-count ceiling |
| RES-04 | a close that crashed between ``scope_mark_closing`` and ``scope_close`` is recoverable (no forever-``closing``) |
| RES-05 | wrong-method and unknown-route requests answer the plugin error envelope (405/404), not FastAPI ``{detail}`` |
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest

from _kit import load

init = load("__init__")
bus = load("bus")
tools = load("tools")
loop_driver = load("loop_driver")
watchdog = load("watchdog")

PREFIX = "/api/plugins/hermes-swarm"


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
        self.config: dict[str, str] = {"claims_enforce": "refuse"}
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
        return json.dumps({"ok": True, "subagent_id": f"sa-res-{self._seq}"})


_SESSIONS = ("res_pri", "res_coord", "res_worker", "res_ver", "res_w2")


@pytest.fixture()
def res_env(tmp_path, monkeypatch):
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


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _open_root(conn, scope_id: str, owner: str = "res_pri") -> None:
    bus.scope_open(conn, root_swarm_id=scope_id, scope_id=scope_id, owner_session=owner, tier="B", vision_anchor=scope_id)


def _writer_step(conn, scope_id: str, *, session: str, name: str) -> int:
    bus.roster_upsert(conn, scope_id, session, role_name=name, role_profile="coder", parent_session="res_coord")
    step_id = bus.step_create(conn, scope_id, name=name, role_profile="coder", lane_key=name)
    bus.step_claim_cas(conn, scope_id, session, role_name=name, lane_key=name, step_id=step_id)
    bus.artifact_add(conn, scope_id, session, f"{name}.diff", type_value="delta", body="diff --git", step_id=step_id, attempt=1)
    bus.evidence_record(conn, scope_id, step_id, 1, session, "pytest -q", 0, git_tree_sha="")
    bus.step_submit(conn, scope_id, step_id, session, "done", summary=f"{name} implemented",
                    files_changed=[f"src/{name}.py"], git_tree_sha="")
    return step_id


def _judge_step(conn, scope_id: str, *, session: str = "res_ver", name: str = "qa") -> int:
    bus.roster_upsert(conn, scope_id, session, role_name=name, role_profile="verifier", parent_session="res_coord")
    step_id = bus.step_create(conn, scope_id, name=name, role_profile="verifier", lane_key=name)
    bus.step_claim_cas(conn, scope_id, session, role_name=name, lane_key=name, step_id=step_id)
    conn.execute("UPDATE steps SET status='done', ended_ts=? WHERE scope_id=? AND step_id=?", (time.time(), scope_id, step_id))
    conn.commit()
    return step_id


def _park_roster(conn, scope_id: str) -> None:
    conn.execute("UPDATE roster SET state='waiting' WHERE scope_id=?", (scope_id,))
    conn.commit()


def _scope_state(conn, scope_id: str) -> str:
    row = conn.execute("SELECT state FROM scopes WHERE scope_id=?", (scope_id,)).fetchone()
    return str(row["state"] if row is not None else "")


def _close(session: str, scope_id: str, **extra: Any) -> dict:
    payload = {"action": "close", "scope_id": scope_id, "summary": "closing", **extra}
    return json.loads(tools.hive_scope(payload, session_id=session))


# ---------------------------------------------------------------------------
# RES-01: force close names the skipped writers and who closed the scope
# ---------------------------------------------------------------------------
def test_res01_force_close_payload_names_skipped_writers_and_closer(res_env):
    conn = res_env["conn"]
    root = "sw-res-01"
    _open_root(conn, root)
    step_id = _writer_step(conn, root, session="res_worker", name="api")
    _judge_step(conn, root)

    # A writer that is skipped *after* producing a delta is unverified work, not no work.
    conn.execute("UPDATE steps SET status='skipped', ended_ts=? WHERE scope_id=? AND step_id=?", (time.time(), root, step_id))
    conn.commit()
    _park_roster(conn, root)

    refused = _close("res_pri", root)
    assert refused["ok"] is False and refused.get("error_code") == "verification_gate", refused

    forced = _close("res_pri", root, force=True)
    assert forced["ok"] is True and forced["closed"] is True, forced
    assert forced["verified"] is False, forced
    assert forced.get("forced") is True, forced
    assert "closed_by" not in forced, forced  # internal plumbing, never echoed to the agent
    assert forced.get("skipped_writers") == ["api"], forced
    skipped_detail = forced.get("skipped_writer_steps") or []
    assert skipped_detail and int(skipped_detail[0]["step_id"]) == step_id, forced
    assert skipped_detail[0].get("skipped") is True, forced
    assert _scope_state(conn, root) == "closed"
    assert str(conn.execute("SELECT closed_by FROM scopes WHERE scope_id=?", (root,)).fetchone()["closed_by"]) == "forced"


def test_res01b_verified_close_does_not_claim_skipped_writers(res_env):
    conn = res_env["conn"]
    root = "sw-res-01b"
    _open_root(conn, root)
    step_id = _writer_step(conn, root, session="res_worker", name="api")
    _judge_step(conn, root)
    bus.verdict_record(conn, root, step_id, 1, "res_ver", "PASS", "api verified independently")
    _park_roster(conn, root)

    out = _close("res_pri", root)
    assert out["ok"] is True and out["verified"] is True, out
    assert "skipped_writers" not in out, out
    assert out.get("forced") is not True, out


# ---------------------------------------------------------------------------
# RES-02: skip of an already-done step is a no-op, not a silent "skipped"
# ---------------------------------------------------------------------------
def test_res02_skip_of_done_step_reports_no_change(res_env):
    conn = res_env["conn"]
    root = "sw-res-02"
    _open_root(conn, root)
    step_id = _writer_step(conn, root, session="res_worker", name="api")

    skipped = json.loads(tools.hive_task(
        {"action": "skip", "scope_id": root, "task": step_id, "summary": "not needed"},
        session_id="res_pri",
    ))
    assert skipped["ok"] is True, skipped
    assert skipped["status"] == "done", skipped
    assert skipped.get("skipped") is False and skipped.get("changed") is False, skipped
    assert skipped.get("already_terminal") is True, skipped
    assert "nothing was changed" in str(skipped.get("next") or ""), skipped

    row = conn.execute("SELECT status FROM steps WHERE scope_id=? AND step_id=?", (root, step_id)).fetchone()
    assert str(row["status"]) == "done"

    # The no-op must not launder an unverified writer past the close gate.
    _park_roster(conn, root)
    refused = _close("res_pri", root)
    assert refused["ok"] is False and refused.get("error_code") == "verification_gate", refused


def test_res02b_skip_of_live_step_still_reports_skipped(res_env):
    conn = res_env["conn"]
    root = "sw-res-02b"
    _open_root(conn, root)
    bus.roster_upsert(conn, root, "res_w2", role_name="ui", role_profile="coder", parent_session="res_coord")
    step_id = bus.step_create(conn, root, name="ui", role_profile="coder", lane_key="ui")
    bus.step_claim_cas(conn, root, "res_w2", role_name="ui", lane_key="ui", step_id=step_id)

    out = json.loads(tools.hive_task(
        {"action": "skip", "scope_id": root, "task": step_id, "summary": "dropped"},
        session_id="res_pri",
    ))
    assert out["ok"] is True and out["status"] == "skipped", out
    assert out.get("changed") is True and out.get("skipped") is True, out
    assert "already_terminal" not in out, out
    assert str(conn.execute("SELECT status FROM steps WHERE scope_id=? AND step_id=?", (root, step_id)).fetchone()["status"]) == "skipped"


# ---------------------------------------------------------------------------
# RES-03: limits() advertises concurrency, never an unenforced child-count cap
# ---------------------------------------------------------------------------
def test_res03_limits_advertise_child_concurrency_not_a_count_cap(res_env):
    conn = res_env["conn"]
    bus.set_limits(children_max=16, source="config")
    lim = bus.limits()
    assert lim["children_max"] == 16 and lim["children_concurrency_max"] == 16, lim
    assert lim["children_max_semantics"] == "concurrent_child_turns", lim
    assert lim["children_count_cap"] == 0, lim
    # Fan-out stays uncapped by role/child count: the advertised number is not a sibling ceiling.
    assert lim["tree_cap"] == 0 and lim["member_cap"] == 0, lim

    root = "sw-res-03"
    _open_root(conn, root)
    bus.roster_upsert(conn, root, "res_coord", role_name="coordinator", role_profile="coordinator", parent_session="res_pri")
    workers = [
        {"role": "coder", "name": f"sib-{i:02d}", "brief": f"task {i}", "paths": [f"pkg_{i}/**"]}
        for i in range(20)
    ]
    out = json.loads(tools.hive_spawn({"scope_id": root, "workers": workers}, session_id="res_coord"))
    assert out.get("ok") is True and len(out.get("spawned") or []) == 20, out
    bus.set_limits(children_max=0, source="fallback")


# ---------------------------------------------------------------------------
# RES-04: a crashed two-phase close is recoverable instead of wedging 'closing'
# ---------------------------------------------------------------------------
def test_res04_stuck_closing_scope_recovers_on_close_retry(res_env):
    conn = res_env["conn"]
    root = "sw-res-04"
    _open_root(conn, root)
    step_id = _writer_step(conn, root, session="res_worker", name="api")
    _judge_step(conn, root)
    bus.verdict_record(conn, root, step_id, 1, "res_ver", "PASS", "api verified independently")
    _park_roster(conn, root)

    # Simulate a crash between scope_mark_closing (phase 1) and scope_close (phase 2): the row
    # is left 'closing' and the process that owned the close is gone (no live in-process mark).
    conn.execute("UPDATE scopes SET state='closing' WHERE scope_id=?", (root,))
    conn.commit()
    bus._ACTIVE_CLOSING_MARKS.clear()

    recovered = bus.scope_reconcile_stuck_closing(conn, root)
    assert recovered["ok"] is True and recovered["recovered"] == [root], recovered
    assert _scope_state(conn, root) == "open"

    # Crash again, then let the agent-facing close retry heal it (self-healing path).
    conn.execute("UPDATE scopes SET state='closing' WHERE scope_id=?", (root,))
    conn.commit()
    bus._ACTIVE_CLOSING_MARKS.clear()
    out = _close("res_pri", root)
    assert out["ok"] is True and out["closed"] is True, out
    assert out.get("recovered_from_stuck_closing") == [root], out
    assert out["verified"] is True, out
    assert _scope_state(conn, root) == "closed"


def test_res04b_stuck_closing_sweep_leaves_steps_and_verdicts_untouched(res_env):
    conn = res_env["conn"]
    a, b = "sw-res-04b-a", "sw-res-04b-b"
    _open_root(conn, a)
    _open_root(conn, b)
    step_a = _writer_step(conn, a, session="res_worker", name="api")
    _judge_step(conn, a)
    bus.verdict_record(conn, a, step_a, 1, "res_ver", "PASS", "api verified independently")
    for sid in (a, b):
        conn.execute("UPDATE scopes SET state='closing' WHERE scope_id=?", (sid,))
    conn.commit()
    bus._ACTIVE_CLOSING_MARKS.clear()
    before = conn.execute("SELECT COUNT(*) AS n FROM steps WHERE scope_id IN (?, ?)", (a, b)).fetchone()["n"]
    verdicts_before = conn.execute("SELECT COUNT(*) AS n FROM artifacts WHERE scope_id=? AND type='verdict'", (a,)).fetchone()["n"]

    swept = bus.scope_reconcile_stuck_closing(conn)
    assert sorted(swept["recovered"]) == sorted([a, b]), swept
    assert _scope_state(conn, a) == "open" and _scope_state(conn, b) == "open"
    after = conn.execute("SELECT COUNT(*) AS n FROM steps WHERE scope_id IN (?, ?)", (a, b)).fetchone()["n"]
    assert after == before
    assert str(conn.execute("SELECT status FROM steps WHERE scope_id=? AND step_id=?", (a, step_a)).fetchone()["status"]) == "done"
    assert conn.execute("SELECT COUNT(*) AS n FROM artifacts WHERE scope_id=? AND type='verdict'", (a,)).fetchone()["n"] == verdicts_before
    # Recovery never fabricates verification: the gate still evaluates from scratch.
    assert bus.scope_verification_summary(conn, a)["has_judge_pass"] is True
    assert bus.scope_qa_gate(conn, a)["ok"] is True


def test_res04c_inflight_close_refuses_with_typed_operator_action(res_env):
    conn = res_env["conn"]
    root = "sw-res-04c"
    _open_root(conn, root)
    _park_roster(conn, root)

    first = bus.scope_mark_closing(conn, root)
    assert first["ok"] is True and first["closing"] is True, first
    blocked = bus.scope_mark_closing(conn, root)
    assert blocked["ok"] is False and blocked.get("error_code") == "scope_close_in_progress", blocked
    assert blocked.get("operator_action"), blocked

    swept = bus.scope_reconcile_stuck_closing(conn, root)
    assert swept["recovered"] == [], swept
    assert swept["skipped"] and swept["skipped"][0]["operator_action"] == "wait_for_inflight_close", swept
    # The in-flight close still owns the scope: it is not stolen by the reconciler.
    assert _scope_state(conn, root) == "closing"


# ---------------------------------------------------------------------------
# RES-05: wrong-method (405) and unknown route (404) use the plugin envelope
# ---------------------------------------------------------------------------
@pytest.fixture()
def api_client(res_env):
    from fastapi import FastAPI
    from starlette.testclient import TestClient

    api = load("dashboard.plugin_api")
    app = FastAPI()
    app.include_router(api.router, prefix=PREFIX)
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client


def test_res05_wrong_method_is_typed_405(api_client):
    resp = api_client.request("DELETE", f"{PREFIX}/state")
    assert resp.status_code == 405, resp.text
    body = resp.json()
    assert body["ok"] is False, body
    assert body["error_code"] == "method_not_allowed", body
    assert body["http_status"] == 405, body
    assert "GET" in body["allowed_methods"], body
    assert "GET" in resp.headers.get("allow", ""), dict(resp.headers)
    assert "detail" not in body, body


def test_res05b_wrong_method_on_post_route_is_typed_405(api_client):
    resp = api_client.get(f"{PREFIX}/say")
    assert resp.status_code == 405, resp.text
    body = resp.json()
    assert body["error_code"] == "method_not_allowed" and body["http_status"] == 405, body
    assert "POST" in body["allowed_methods"], body


def test_res05c_unknown_route_is_typed_404(api_client):
    resp = api_client.get(f"{PREFIX}/does-not-exist")
    assert resp.status_code == 404, resp.text
    body = resp.json()
    assert body["ok"] is False, body
    assert body["error_code"] == "not_found", body
    assert body["http_status"] == 404, body
    assert "detail" not in body, body
