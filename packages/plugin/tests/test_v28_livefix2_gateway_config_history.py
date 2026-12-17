"""Wave live-fix2: gateway activity lease, config-path warning flood, history step visibility.

Hermetic tests only: throwaway ``HERMES_HOME`` + SQLite bus, no LLM calls, no network.
"""

from __future__ import annotations

import contextlib
import json
import logging
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from _kit import load

bus = load("bus")
tools = load("tools")
hooks_config = load("_hooks.config")
runtime_state = load("runtime_state")
recitation = load("_brain.recitation")
commands = load("commands")
watchdog = load("watchdog")

_RECITATION_KEYS = (
    "recitation_interval_calls",
    "repeat_error_threshold",
    "log_spill_threshold_chars",
    "handover_max_entries",
)
_HOST_SEGMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
_HOST_RESERVED_ROOTS = frozenset({"model", "plugins", "security", "settings"})


def _host_key_ok(key: object) -> bool:
    """Mirror hermes_cli.plugins_state._plugin_relative_segments validation."""
    if not isinstance(key, str) or not key or "/" in key or "\\" in key:
        return False
    segments = key.split(".")
    if segments[0].lower() in _HOST_RESERVED_ROOTS:
        return False
    return all(_HOST_SEGMENT_RE.fullmatch(segment) for segment in segments)


class _StrictHostCtx:
    """PluginContext double whose get_config rejects reserved paths exactly like the host."""

    def __init__(self, settings: dict | None = None) -> None:
        self.settings = dict(settings or {})
        self.rejected: list[object] = []
        self.valid_reads: list[str] = []

    def get_config(self, key, default=None):
        if not _host_key_ok(key):
            self.rejected.append(key)
            logging.getLogger("hermes_cli.plugins").warning(
                "Rejected config path %r from plugin hermes-swarm", key
            )
            raise ValueError("global, cross-plugin, and traversal paths are forbidden")
        self.valid_reads.append(str(key))
        return self.settings.get(key, default)

    def set_config(self, key, value):
        if not _host_key_ok(key):
            raise ValueError("bad key")
        self.settings[str(key)] = value


@pytest.fixture()
def env(tmp_path, monkeypatch):
    home = tmp_path / "hermes-home"
    local = tmp_path / "localappdata"
    home.mkdir(parents=True, exist_ok=True)
    local.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)
    monkeypatch.delenv("HERMES_SWARM_DATA_DIR", raising=False)
    monkeypatch.delenv("HERMES_SWARM_GATEWAY_LEASE_TTL_S", raising=False)
    for name in ("HERMES_SWARM_RECITATION_INTERVAL_CALLS", "RECITATION_INTERVAL_CALLS"):
        monkeypatch.delenv(name, raising=False)
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    conn = bus.connect(db)
    recitation.reset_state()
    for name in _RECITATION_KEYS:
        with contextlib.suppress(Exception):
            recitation.set_setting(name, None)
    hooks_config.reset_internal_warnings()
    yield SimpleNamespace(tmp=tmp_path, home=home, conn=conn, db=db, base=Path(db).parent)
    recitation.reset_state()
    for name in _RECITATION_KEYS:
        with contextlib.suppress(Exception):
            recitation.set_setting(name, None)
    runtime_state.set_plugin_ctx(None)
    hooks_config.reset_internal_warnings()
    with contextlib.suppress(Exception):
        watchdog.reset_state_for_tests()
    with contextlib.suppress(Exception):
        bus.close_lineage_writer()
    with contextlib.suppress(Exception):
        bus.close_pooled(db)


def _repo(tmp_path: Path, name: str = "repo") -> Path:
    path = tmp_path / name
    path.mkdir(parents=True, exist_ok=True)
    (path / "README.md").write_text("seed\n", encoding="utf-8")
    return path


def _open(repo: Path, session: str, *, goal: str = "ship the parser fix") -> dict:
    return json.loads(tools.hive_scope({"action": "open", "goal": goal, "cwd": str(repo)}, session_id=session))


# ── config path rejection / warning flood ────────────────────────────────────


def test_recitation_legacy_config_key_never_reaches_host_validator(env, caplog):
    (env.home / "config.yaml").write_text(
        "plugins:\n  hermes-swarm:\n    config:\n      recitation_interval_calls: 7\n",
        encoding="utf-8",
    )
    host = _StrictHostCtx(settings={"profile": "auto"})
    runtime_state.set_plugin_ctx(host)

    # Transparent proxy still delegates valid plugin-relative keys to the host.
    assert runtime_state.get_plugin_ctx().get_config("profile") == "auto"
    assert host.valid_reads == ["profile"]

    caplog.set_level(logging.WARNING, logger="hermes_cli.plugins")
    for _ in range(8):
        assert recitation.get_int_setting("recitation_interval_calls", 3) == 7
    assert host.rejected == []
    assert "Rejected config path" not in caplog.text

    # Legacy blob lookup is served locally; invalid global paths default without touching host.
    ctx = runtime_state.get_plugin_ctx()
    assert ctx.get_config("plugins.hermes-swarm.config", {})["recitation_interval_calls"] == 7
    assert ctx.get_config("model.provider", "fallback") == "fallback"
    assert ctx.get_config("plugins.someone-else.config", "fallback") == "fallback"
    assert host.rejected == []


def test_config_reader_supports_host_entries_layout_and_host_wins(env):
    (env.home / "config.yaml").write_text(
        "plugins:\n"
        "  hermes-swarm:\n"
        "    config:\n"
        "      max_spawn_depth: 3\n"
        "      profile: P3\n"
        "  entries:\n"
        "    hermes-swarm:\n"
        "      settings:\n"
        "        max_spawn_depth: 7\n"
        "        recitation_interval_calls: 11\n",
        encoding="utf-8",
    )
    overrides = hooks_config._read_yaml_plugin_overrides()
    assert overrides["max_spawn_depth"] == 7  # entries.settings wins over legacy
    assert overrides["profile"] == "P3"  # legacy-only keys survive
    assert overrides["recitation_interval_calls"] == 11

    host = _StrictHostCtx(settings={"recitation_interval_calls": 5})
    runtime_state.set_plugin_ctx(host)
    # Explicit host-plugin setting beats the config.yaml snapshot.
    assert recitation.get_int_setting("recitation_interval_calls", 3) == 5
    assert host.rejected == []


# ── history step visibility ──────────────────────────────────────────────────


def test_history_and_command_show_open_scope_pending_steps(env):
    repo = _repo(env.tmp)
    opened = _open(repo, "sess_owner", goal="neon snake")
    swarm = opened["scope_id"]
    step_b = bus.step_create(env.conn, swarm, "builder-1", role_profile="coder")
    step_v = bus.step_create(env.conn, swarm, "verifier-1", role_profile="verifier")

    # The catalog row was written at open, before steps existed: history must read the live board.
    catalog_row = bus.catalog_get(swarm, base_db_path=env.db)
    assert catalog_row is not None and int(catalog_row.get("steps_total") or 0) == 0

    hist = json.loads(tools.hive_scope({"action": "history", "repo": "all"}, session_id="sess_owner"))
    assert hist["ok"] is True and hist["count"] == 1
    row = hist["swarms"][0]
    assert row["swarm_id"] == swarm
    assert row["state"] == "open"
    assert row["available"] is True
    assert row["steps_total"] == 2 and row["steps_done"] == 0

    inspected = json.loads(
        tools.hive_scope({"action": "inspect_archive", "target_swarm_id": swarm}, session_id="sess_owner")
    )
    assert inspected["ok"] is True and inspected["available"] is True
    assert inspected["steps"] == {"pending": 2}
    assert inspected["swarm"]["steps_total"] == 2 and inspected["swarm"]["steps_done"] == 0

    class _CmdCtx:
        def dispatch_tool(self, name, args, session_id=""):
            assert name == "hive_scope"
            return tools.hive_scope(args, session_id=session_id)

    text = commands._make_swarm_launch_handler(_CmdCtx())("history --all", session_id="sess_owner")
    assert "Past swarms" in text and "neon snake" in text
    assert "open" in text and "0/2 tasks" in text
    assert "no tasks" not in text

    env.conn.execute("UPDATE steps SET status='done' WHERE scope_id=? AND step_id=?", (swarm, step_b))
    env.conn.commit()
    hist2 = json.loads(tools.hive_scope({"action": "history", "repo": "all"}, session_id="sess_owner"))
    row2 = hist2["swarms"][0]
    assert row2["steps_total"] == 2 and row2["steps_done"] == 1
    assert step_v  # second step still visible/unfinished


# ── advisory gateway active-work lease ───────────────────────────────────────


def test_gateway_lease_tracks_active_swarm_and_expires(env):
    repo = _repo(env.tmp)
    opened = _open(repo, "sess_owner", goal="build snake")
    swarm = opened["scope_id"]
    bus.step_create(env.conn, swarm, "builder-1", role_profile="coder")
    bus.step_create(env.conn, swarm, "verifier-1", role_profile="verifier")

    lease = watchdog.renew_gateway_activity_lease(db_paths=[env.db], ctx=_StrictHostCtx())
    assert lease["active"] is True and lease["advisory"] is True
    assert lease["scope_count"] == 1 and lease["steps_unfinished"] == 2
    assert lease["scopes"][0]["scope_id"] == swarm
    assert lease["expires_ts"] == pytest.approx(lease["updated_ts"] + lease["ttl_s"])
    assert lease["host_api"]["available"] is False
    assert "run_idle_exit" in lease["host_boundary"]
    assert "PluginContext" in lease["host_boundary"]

    lease_path = env.home / "plugin-data" / "hermes-swarm" / "active-work-lease.json"
    assert lease_path.is_file()
    on_disk = json.loads(lease_path.read_text(encoding="utf-8"))
    assert on_disk["active"] is True and on_disk["steps_unfinished"] == 2

    status = watchdog.gateway_lease_status()
    assert status["active"] is True and status["fresh"] is True and status["expired"] is False
    assert watchdog.get_status()["gateway_lease"]["active"] is True
    stale = watchdog.gateway_lease_status(now=lease["expires_ts"] + 1.0)
    assert stale["active"] is True and stale["fresh"] is False and stale["expired"] is True

    env.conn.execute("UPDATE steps SET status='done' WHERE scope_id=?", (swarm,))
    env.conn.commit()
    lease2 = watchdog.renew_gateway_activity_lease(db_paths=[env.db], ctx=_StrictHostCtx())
    assert lease2["active"] is False and lease2["scope_count"] == 0
    assert not lease_path.exists()
    assert watchdog.gateway_lease_status()["active"] is False
