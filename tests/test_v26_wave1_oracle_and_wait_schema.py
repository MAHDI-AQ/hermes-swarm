"""v25.1 Wave 1 integration: oracle preflight at scope open, packet rendering, wait schema.

Covers the two wiring gaps left between ``_oracles`` (Wave 1.4) and its callers in
``docs/v26/AUTONOMIC-SWARM-PLAN.md`` §1.4 / §1.3:

* ``_tools/scope.py`` runs the 200 ms toolchain preflight at ``scope_open`` and
  persists it on ``scopes.oracle_manifest_json`` (merged under ``toolchain`` next to
  whatever a domain pack wrote), bounded by its TTL so a later open is one row read;
* ``_runner/work_packet.py`` renders ``oracle_packet_lines`` right after the
  ``Checks:`` line, read-only (a packet compile never probes the host) and
  fail-open (a broken oracle helper cannot cost a worker its brief);
* ``schemas.py`` advertises the claim-wait runtime that already exists —
  ``wait_on_conflict`` / ``wait_timeout_s`` and the ``wait_status`` /
  ``wait_cancel`` lease ops — so a model can discover it.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from _kit import PLUGIN_DIR, load

init = load("__init__")
bus = load("bus")
tools = load("tools")
schemas = load("schemas")
loop_driver = load("loop_driver")
watchdog = load("watchdog")
work_packet = load("_runner.work_packet")
verification = load("_bus.verification")

OWNER = "pri_w1_oracle"


class _Ctx:
    """Minimal PluginContext stand-in: registers handlers, fakes spawns/wakes."""

    def __init__(self, cwd: Path | None = None) -> None:
        self._cwd = str(cwd or "")
        self.config: dict[str, str] = {"claims_enforce": "refuse"}
        self.tools: list[dict] = []
        self.hooks: dict[str, object] = {}
        self.commands: dict[str, dict] = {}
        self.skills: dict[str, object] = {}
        self.prompt_sections: dict[str, object] = {}
        self.injected: list[tuple[str, str]] = []
        self._seq = 0

    def session_cwd(self) -> str:
        return self._cwd

    def get_config(self, key, default=None):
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
        return json.dumps({"ok": True, "subagent_id": f"sa-w1-{self._seq}"})


def _make_repo(path: Path) -> None:
    """A tiny project dir the preflight can classify (pytest is importable in tests)."""
    (path / "tests").mkdir(parents=True, exist_ok=True)
    (path / "pyproject.toml").write_text("[tool.pytest.ini_options]\naddopts = '-q'\n", encoding="utf-8")
    (path / "src").mkdir(exist_ok=True)
    (path / "src" / "app.py").write_text("def main():\n    return 1\n", encoding="utf-8")


@pytest.fixture()
def env(tmp_path, monkeypatch):
    home = tmp_path / "hermes_home"
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    for var in ("HERMES_SWARM_DB", "HERMES_SWARM_DB_PATH", "HERMES_SWARM_BUS_DB"):
        monkeypatch.delenv(var, raising=False)

    ws = tmp_path / "workspace"
    _make_repo(ws)
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    monkeypatch.setattr(init, "_db_path", lambda: db)

    loop_driver.reset_runtime_for_start()
    watchdog.reset_state_for_tests()
    ctx = _Ctx(cwd=ws)
    init.register(ctx)
    tools.set_ctx(ctx)
    watchdog.set_plugin_ctx(ctx)
    init._PLUGIN_CTX = ctx  # noqa: SLF001 - mirrors the host lifecycle
    for sess in (OWNER, "w_w1_oracle"):
        init.mark_swarm_opt_in(sess)
    conn = bus.connect(db)
    try:
        yield {"db": db, "conn": conn, "ctx": ctx, "ws": ws}
    finally:
        watchdog.stop(timeout_s=1.0)
        watchdog.reset_state_for_tests()
        loop_driver.shutdown_runtime()
        loop_driver.reset_runtime_for_start()
        tools.set_ctx(None)
        watchdog.set_plugin_ctx(None)
        init._PLUGIN_CTX = None  # noqa: SLF001
        bus.close_pooled(db)


def _count_preflight(monkeypatch) -> dict[str, int]:
    """Count real preflight runs without changing what they return."""
    pre_mod = verification._oracle_mods()[0]
    real = pre_mod.run_preflight
    calls = {"n": 0}

    def _counting(*args, **kwargs):
        calls["n"] += 1
        return real(*args, **kwargs)

    monkeypatch.setattr(pre_mod, "run_preflight", _counting)
    return calls


def _open_scope(ws: Path, scope_id: str, **extra) -> dict:
    args = {
        "action": "open",
        "goal": "Teach the swarm the checks that exist here",
        "scope_id": scope_id,
        "cwd": str(ws),
        **extra,
    }
    payload = json.loads(tools.hive_scope(args, session_id=OWNER))
    assert payload.get("ok") is True, payload
    return payload


def _same_path(left: str, right: Path) -> bool:
    return os.path.normcase(os.path.realpath(str(left))) == os.path.normcase(os.path.realpath(str(right)))


# ---------------------------------------------------------------------------
# 1. scope_open runs and persists the toolchain manifest
# ---------------------------------------------------------------------------
def test_scope_open_persists_toolchain_manifest(env, monkeypatch):
    conn, ws = env["conn"], env["ws"]
    sid = "sw-w1-oracle-open"
    calls = _count_preflight(monkeypatch)

    _open_scope(ws, sid, oracle_manifest={"pack_checks": {"kept": True}})

    assert calls["n"] == 1, "scope_open must run the toolchain preflight exactly once"
    row = conn.execute("SELECT oracle_manifest_json FROM scopes WHERE scope_id=?", (sid,)).fetchone()
    doc = json.loads(row["oracle_manifest_json"])
    # The preflight adds its own key and never replaces a domain pack's document.
    assert doc["pack_checks"] == {"kept": True}
    entry = doc["toolchain"]
    assert entry["cap_ms"] == 200
    assert _same_path(entry["project_root"], ws)
    assert any(str(c).endswith("-m pytest -q") for c in entry["commands"]), entry["commands"]

    # Bounded: a later touch reuses the fresh entry, so it is a row read, not a probe.
    bus.scope_oracle_manifest(conn, sid)
    bus.oracle_packet_lines(conn, sid)
    assert calls["n"] == 1


def test_scope_open_is_fail_open_when_oracles_are_unavailable(env, monkeypatch):
    """A broken oracle helper must never fail the scope open that hosts it."""
    conn, ws = env["conn"], env["ws"]
    sid = "sw-w1-oracle-failopen"

    def _boom(*_a, **_k):
        raise RuntimeError("oracle glue exploded")

    monkeypatch.setattr(verification, "scope_oracle_manifest", _boom)
    res = _open_scope(ws, sid)  # still ok=True
    assert res.get("ok") is True, res
    sc = bus.scope_get(conn, sid)
    assert sc is not None and sc.get("state") == "open" and sc.get("scope_id") == sid


# ---------------------------------------------------------------------------
# 2. compile_work_packet renders the oracle commands after the Checks line
# ---------------------------------------------------------------------------
def test_compile_work_packet_renders_oracle_commands(env, monkeypatch):
    conn, ws = env["conn"], env["ws"]
    sid = "sw-w1-oracle-packet"
    _open_scope(ws, sid)

    step_id = work_packet._create_step(
        conn,
        sid,
        name="coder-1",
        role_profile="coder",
        objective="Add the form handler in src/app.py",
        allowed_paths=["src/app.py"],
        acceptance_cmd="python -m pytest -q tests/test_form.py",
    )
    calls = _count_preflight(monkeypatch)
    text = work_packet.compile_work_packet(conn, sid, step_id)

    assert "Checks: python -m pytest -q tests/test_form.py" in text
    assert "Available checks (200 ms preflight):" in text
    assert "-m pytest -q" in text
    assert text.index("Checks:") < text.index("Available checks"), "oracle lines must follow the Checks line"
    assert calls["n"] == 0, "compiling a packet must never probe the host"


def test_compile_work_packet_without_manifest_still_renders(env):
    """A scope opened straight through the bus has no manifest yet: the packet is unchanged."""
    conn, ws = env["conn"], env["ws"]
    sid = "sw-w1-oracle-bare"
    bus.scope_open(
        conn,
        root_swarm_id=sid,
        owner_session=OWNER,
        tier="B",
        vision_anchor={"goal": "bare scope"},
        loop_spec={"project_root": str(ws), "cwd": str(ws)},
        plan_json={},
    )
    step_id = work_packet._create_step(
        conn, sid, name="coder-2", role_profile="coder", objective="Touch src/app.py", allowed_paths=["src/app.py"]
    )
    text = work_packet.compile_work_packet(conn, sid, step_id)
    assert "You are @coder-2" in text
    # Rendering the lines lazily runs the preflight once; the packet still compiles.
    assert "-m pytest -q" in text
    assert bus.oracle_packet_lines(conn, sid)


def test_compile_work_packet_is_fail_open_when_oracle_helper_raises(env, monkeypatch):
    conn, ws = env["conn"], env["ws"]
    sid = "sw-w1-oracle-boom"
    _open_scope(ws, sid)

    step_id = work_packet._create_step(
        conn, sid, name="coder-3", role_profile="coder", objective="Touch src/app.py", allowed_paths=["src/app.py"]
    )
    real_bus = work_packet._bus

    class _FlakyBus:
        def __getattr__(self, name):
            return getattr(real_bus, name)

        def oracle_packet_lines(self, *_a, **_k):
            raise RuntimeError("oracle glue exploded")

    monkeypatch.setattr(work_packet, "_bus", _FlakyBus())
    text = work_packet.compile_work_packet(conn, sid, step_id)
    assert "You are @coder-3" in text
    assert "Available checks" not in text


# ---------------------------------------------------------------------------
# 3. the claim-wait runtime is discoverable in the tool schema
# ---------------------------------------------------------------------------
def test_hive_task_schema_advertises_claim_wait():
    props = schemas.HIVE_TASK["parameters"]["properties"]

    assert props["wait_on_conflict"]["type"] == "boolean"
    assert props["wait_timeout_s"]["type"] == "integer"
    assert props["wait_timeout_s"]["minimum"] >= 1
    assert props["wait_timeout_s"]["maximum"] == 1800

    expected_ops = {"renew", "release", "transfer", "history", "wait_status", "wait_cancel"}
    assert set(props["op"]["enum"]) == expected_ops

    # Runtime parity: every advertised op is accepted by the handler that implements it.
    tasks_src = (PLUGIN_DIR / "_tools" / "tasks.py").read_text(encoding="utf-8")
    for op in sorted(expected_ops):
        assert f'"{op}"' in tasks_src, f"schema advertises op {op!r} that _tools/tasks.py never handles"
    for prop in ("wait_on_conflict", "wait_timeout_s"):
        assert f'"{prop}"' in tasks_src, f"schema advertises {prop!r} that the runtime never reads"

    # Still a plain JSON-serialisable tool schema sent to models.
    assert json.loads(json.dumps(schemas.HIVE_TASK))["name"] == "hive_task"
