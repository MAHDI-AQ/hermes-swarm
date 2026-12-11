"""V25.8 logical capacity governor ↔ plugin integration tests.

The engine (``_bus/capacity.py``) is already unit-tested; this file proves the
plugin wiring: ``hive_spawn`` acquires/queues a logical active session when the
host configured capacity (and skips admission when it did not), the lifecycle
hooks park/unpark/retire/expire it, the host/config profile is read with the
unconfigured defaults, and the Board exposes the ``capacity`` object.

Every engine value below is a small generic test fixture — the plugin must carry
no owner-specific profile. Everything runs inside a throwaway ``HERMES_HOME``; no
live DB, no model calls.
"""

from __future__ import annotations

import contextlib
import json
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from _kit import load

init = load("__init__")
bus = load("bus")
tools = load("tools")
loop_driver = load("loop_driver")
watchdog = load("watchdog")
board_state = load("board_state")
capacity = load("_bus.capacity")

#: Generic host-supplied profile catalog (decode width + context limit only).
TEST_PROFILE_SPECS = {
    "wide": {"decode_slots": 8, "context_limit": 64_000, "tps_class": "batch"},
    "deep": {"decode_slots": 2, "context_limit": 128_000, "tps_class": "normal"},
}
TOO_LARGE_CONTEXT = 150_000


# --------------------------------------------------------------------------- #
# Minimal host-shaped context
# --------------------------------------------------------------------------- #


class _FakeCtx:
    def __init__(self, cwd: Path, config: dict | None = None) -> None:
        self._cwd = str(cwd)
        self.config = dict(config or {"claims_enforce": "refuse"})
        self._lock = threading.Lock()
        self.tools: list[dict] = []
        self.hooks: dict[str, object] = {}
        self.commands: dict[str, dict] = {}
        self.skills: dict[str, object] = {}
        self.prompt_sections: dict[str, object] = {}
        self.delegation_providers: list[object] = []
        self.injected: list[tuple[str, str]] = []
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

    def register_delegation_provider(self, provider):
        self.delegation_providers.append(provider)

    def on_unload(self, fn):
        pass

    def inject_message(self, content, *, session_key=""):
        with self._lock:
            self.injected.append((session_key, content))
        return True

    def dispatch_tool(self, name, args=None, *, session_id=""):
        payload = dict(args or {})
        with self._lock:
            self._seq += 1
            seq = self._seq
        if name == "delegate_task":
            return json.dumps({"ok": True, "subagent_id": f"cap-sa-{seq}"})
        if name in tools.TOOL_HANDLERS:
            return tools.TOOL_HANDLERS[name](payload, session_id=session_id)
        return json.dumps({"ok": False, "error": f"unknown tool {name}"})


@pytest.fixture(autouse=True)
def _fresh_capacity():
    capacity.reset_capacity()
    yield
    capacity.reset_capacity()


@pytest.fixture
def cap_env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)
    monkeypatch.delenv(capacity.CAPACITY_ENV_JSON, raising=False)
    ws = tmp_path / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(ws)

    capacity.reset_capacity()
    loop_driver.reset_runtime_for_start()
    ctx = _FakeCtx(cwd=ws, config={"claims_enforce": "refuse", "activation_mode": "dynamic"})
    init.register(ctx)
    tools.set_ctx(ctx)
    watchdog.set_plugin_ctx(ctx)
    yield SimpleNamespace(tmp_path=tmp_path, ws=ws, ctx=ctx)

    with contextlib.suppress(Exception):
        watchdog.stop(timeout_s=1.0)
    capacity.reset_capacity()
    loop_driver.shutdown_runtime()
    loop_driver.reset_runtime_for_start()
    tools.set_ctx(None)


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def _profile(**overrides):
    """A generic configured capacity profile (host/config route)."""
    base = {
        "profile": "wide",
        "active_sessions": 8,
        "profiles": TEST_PROFILE_SPECS,
        "max_parked": 0,
        "restore_latency_s": 2.0,
        "auto_pump": False,
    }
    base.update(overrides)
    return base


def _open_scope(owner: str, scope_id: str, goal: str = "capacity test") -> None:
    opened = json.loads(tools.hive_scope({"action": "open", "scope_id": scope_id, "goal": goal}, session_id=owner))
    assert opened["ok"] is True, opened


def _spawn(scope_id: str, name: str, role: str, session_id: str, **extra) -> dict:
    args = {"scope_id": scope_id, "name": name, "role": role, "brief": f"{name} works on {scope_id}", **extra}
    return json.loads(tools.hive_spawn(args, session_id=session_id))


def _conn_for(owner: str):
    db_file = bus.db_path_for_owner(owner)
    return db_file, bus.connect(db_file)


def _roster_row(owner: str, scope_id: str, lane: str):
    db_file, conn = _conn_for(owner)
    try:
        return dict(
            conn.execute(
                "SELECT * FROM roster WHERE scope_id=? AND lower(COALESCE(role_name,''))=lower(?) "
                "ORDER BY started_ts DESC LIMIT 1",
                (scope_id, lane),
            ).fetchone()
        )
    finally:
        bus.close_pooled(db_file)


def _step_row(owner: str, scope_id: str, lane: str):
    db_file, conn = _conn_for(owner)
    try:
        row = conn.execute(
            "SELECT * FROM steps WHERE scope_id=? AND lower(COALESCE(lane_key, name))=lower(?) "
            "ORDER BY step_id DESC LIMIT 1",
            (scope_id, lane),
        ).fetchone()
        return dict(row) if row is not None else None
    finally:
        bus.close_pooled(db_file)


def _bootstrap_coordinator(env, owner: str, scope_id: str, coord_session: str):
    _open_scope(owner, scope_id)
    coord = _spawn(scope_id, "coordinator", "coordinator", owner)
    assert coord["ok"] is True and coord["launched"] is True, coord
    row = _roster_row(owner, scope_id, "coordinator")
    env.ctx.hooks["subagent_start"](
        parent_session_id=owner,
        child_session_id=coord_session,
        child_subagent_id=str(row.get("subagent_id") or ""),
        child_role="coordinator",
        child_goal="coordinate",
    )
    return coord, row


# --------------------------------------------------------------------------- #
# Host / config profile
# --------------------------------------------------------------------------- #


def test_default_capacity_is_unconfigured_and_env_override_configures(monkeypatch, tmp_path):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.delenv(capacity.CAPACITY_ENV_JSON, raising=False)
    capacity.reset_capacity()

    profile = capacity.capacity_profile()
    assert profile["active_sessions"] == 0
    assert profile["profile"] == ""
    assert profile["decode_slots"] == 0
    assert profile["context_limit"] == 0
    assert profile["tps_class"] == ""
    assert profile["profiles"] == {}
    assert profile["max_parked"] == 0

    cfg = capacity.capacity_config()
    assert cfg.configured is False
    assert cfg.reserves() == {"control": 0, "verify": 0, "lead": 0, "elastic": 0}

    # Unconfigured: admission is skipped, never capped.
    skipped = capacity.admit("room-unconfigured", capacity.agent_key("room-unconfigured", 1), role="coder")
    assert skipped.status == capacity.STATUS_NOOP
    assert skipped.reason == "capacity_unconfigured"

    gov = capacity.governor_for("room-unconfigured")
    assert gov.configured is False
    granted = [gov.spawn(capacity.SpawnRequest(agent_id=f"u{i}", role="coder")) for i in range(20)]
    assert all(r.status == capacity.STATUS_GRANTED for r in granted)
    assert capacity.board_capacity("room-unconfigured")["configured"] is False

    # The host configures capacity: the env JSON wins and supplies the profile.
    capacity.reset_capacity()
    monkeypatch.setenv(
        capacity.CAPACITY_ENV_JSON,
        json.dumps({"active_sessions": 6, "profile": "wide", "profiles": TEST_PROFILE_SPECS}),
    )
    cfg_env = capacity.capacity_config()
    assert cfg_env.configured is True
    assert cfg_env.active_sessions == 6
    assert cfg_env.decode_slots == 8
    assert cfg_env.context_limit == 64_000
    assert cfg_env.tps_class == "batch"
    assert cfg_env.reserves() == {"control": 2, "verify": 1, "lead": 1, "elastic": 2}


def test_config_yaml_capacity_profile_is_read_and_env_wins(monkeypatch, tmp_path):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.delenv(capacity.CAPACITY_ENV_JSON, raising=False)
    capacity.reset_capacity()
    (tmp_path / "config.yaml").write_text(
        "plugins:\n"
        "  hermes-swarm:\n"
        "    config:\n"
        "      capacity:\n"
        "        profile: wide\n"
        "        active_sessions: 6\n"
        "        decode_slots: 3\n"
        "        context_limit: 32000\n"
        "        tps_class: batch\n"
        "        max_parked: 8\n"
        "        restore_latency_s: 3.0\n"
        "        lease_ttl_s: 600\n",
        encoding="utf-8",
    )
    cfg = capacity.capacity_config()
    assert cfg.configured is True
    assert cfg.active_sessions == 6
    assert cfg.max_parked == 8
    assert cfg.restore_latency_s == 3.0
    assert cfg.lease_ttl_s == 600.0
    assert cfg.profile == "wide"
    assert cfg.decode_slots == 3
    assert cfg.context_limit == 32_000
    assert cfg.tps_class == "batch"

    # The env JSON is the host's runtime override and wins over the file.
    capacity.reset_capacity()
    monkeypatch.setenv(capacity.CAPACITY_ENV_JSON, json.dumps({"active_sessions": 4}))
    assert capacity.capacity_config().active_sessions == 4


# --------------------------------------------------------------------------- #
# Configured ceiling, context routing (integration surface)
# --------------------------------------------------------------------------- #


def test_configured_ceiling_queues_the_next_admission_and_never_rejects():
    capacity.configure_room("room8", _profile(active_sessions=8))
    results = [capacity.admit("room8", capacity.agent_key("room8", i + 1), role="coder") for i in range(8)]
    assert all(r.status == capacity.STATUS_GRANTED for r in results)
    assert capacity.board_capacity("room8")["active"] == 8

    queued = capacity.admit("room8", capacity.agent_key("room8", 9), role="coder")
    assert queued.status == capacity.STATUS_QUEUED
    assert queued.position == 1
    assert queued.state == capacity.QUEUED
    assert queued.slot_index == -1
    board = capacity.board_capacity("room8")
    assert board["active"] == 8 and board["queued"] == 1
    assert board["latency_class"] == capacity.LATENCY_NOMINAL
    assert board["queued_by_context"]["unspecified"] == 1
    assert board["queued_by_context"] == {"<=limit": 0, ">limit": 0, "unspecified": 1}

    # A retry with the same key is re-evaluated, not double-counted.
    again = capacity.admit("room8", capacity.agent_key("room8", 9), role="coder")
    assert again.status == capacity.STATUS_QUEUED
    assert again.position == 1
    assert capacity.board_capacity("room8")["queued"] == 1


def test_context_routing_over_configured_profiles_never_truncates():
    capacity.configure_room("roomwide", _profile(active_sessions=8))
    for i in range(8):
        r = capacity.admit("roomwide", capacity.agent_key("roomwide", i + 1), role="coder", context_budget=50_000)
        assert r.status == capacity.STATUS_GRANTED
    assert capacity.board_capacity("roomwide")["latency_class"] == capacity.LATENCY_NOMINAL

    queued = capacity.admit("roomwide", capacity.agent_key("roomwide", 9), role="coder", context_budget=50_000)
    assert queued.status == capacity.STATUS_QUEUED
    assert queued.position == 1

    # Above the current profile's limit: queue for a switch, budget intact.
    deep = capacity.admit("roomwide", capacity.agent_key("roomwide", 10), role="researcher", context_budget=100_000)
    assert deep.status == capacity.STATUS_QUEUED
    assert deep.reason == "profile_context_wait"
    assert deep.detail["required_profile"] == "deep"
    assert deep.context_budget == 100_000
    assert capacity.governor_for("roomwide").pending_requests()[1]["context_budget"] == 100_000

    # Above every configured profile: typed fallback asking for a split.
    huge = capacity.admit(
        "roomwide", capacity.agent_key("roomwide", 11), role="researcher", context_budget=TOO_LARGE_CONTEXT
    )
    assert huge.status == capacity.STATUS_FALLBACK
    assert huge.reason == "context_exceeds_profiles"
    assert huge.context_budget == TOO_LARGE_CONTEXT
    assert "split" in huge.fallback.lower()

    board = capacity.board_capacity("roomwide")
    assert board["queued_by_context"] == {"<=limit": 1, ">limit": 1, "unspecified": 0}


@pytest.mark.parametrize("total,fill", [(8, 8), (12, 8), (12, 12)])
def test_saturation_degrades_and_suppresses_speculative_helpers(total, fill):
    room = f"room{total}-{fill}"
    capacity.configure_room(room, _profile(active_sessions=total, decode_slots=2))
    for i in range(fill):
        r = capacity.admit(room, capacity.agent_key(room, i + 1), role="coder")
        assert r.status == capacity.STATUS_GRANTED, r
    board = capacity.board_capacity(room)
    assert board["active"] == fill
    assert board["latency_class"] == capacity.LATENCY_DEGRADED
    assert board["degraded_latency_factor"] == 2.0

    speculative = capacity.admit(room, capacity.agent_key(room, fill + 50), role="researcher", slot_class="helper")
    assert speculative.status == capacity.STATUS_FALLBACK
    assert speculative.reason in ("degraded_latency", "no_helper_slot")

    essential = capacity.admit(
        room,
        capacity.agent_key(room, fill + 60),
        role="researcher",
        slot_class="helper",
        essential=True,
    )
    if fill < total:
        assert essential.status == capacity.STATUS_GRANTED
        assert essential.slot_class == capacity.HELPER
        # At the ceiling even an essential helper falls back (no queueing).
        for i in range(total - (fill + 1)):
            assert capacity.admit(room, capacity.agent_key(room, 1000 + i), role="coder").status == capacity.STATUS_GRANTED
        at_ceiling = capacity.admit(
            room, capacity.agent_key(room, fill + 70), role="researcher", slot_class="helper", essential=True
        )
        assert at_ceiling.status == capacity.STATUS_FALLBACK
        assert at_ceiling.reason == "no_helper_slot"
        assert at_ceiling.fallback == capacity.HELPER_FALLBACK
    else:
        assert essential.status == capacity.STATUS_FALLBACK
        assert essential.reason == "no_helper_slot"
        assert essential.fallback == capacity.HELPER_FALLBACK


def test_control_verify_lead_are_reserved_and_never_starved():
    capacity.configure_room(
        "roomres", _profile(active_sessions=6, control_reserve=2, verify_reserve=1, lead_reserve=1)
    )
    room = "roomres"
    for i in range(6):
        assert capacity.admit(room, capacity.agent_key(room, 100 + i), role="coder").status == capacity.STATUS_GRANTED
    assert capacity.board_capacity(room)["active"] == 6

    for idx, role in ((1, "coordinator"), (2, "verifier"), (3, "lead")):
        result = capacity.admit(room, capacity.agent_key(room, 300 + idx), role=role)
        assert result.status == capacity.STATUS_GRANTED, (role, result)
        assert result.position == 0
    board = capacity.board_capacity(room)
    assert board["active"] == 6  # net active unchanged: borrowers were parked
    assert board["preemptions"] >= 3
    for cls in ("control", "verify", "lead"):
        assert board["used_by_class"][cls] >= 1


def test_reservations_cannot_be_starved_and_wait_graph_is_typed():
    # Nothing parkable and a starved control wait -> capacity_deadlock, not a loop.
    capacity.configure_room(
        "roomdl",
        _profile(
            active_sessions=2,
            decode_slots=2,
            control_reserve=2,
            verify_reserve=0,
            lead_reserve=0,
            control_wait_threshold_s=0.0,
        ),
    )
    room = "roomdl"
    assert capacity.admit(room, capacity.agent_key(room, 1), role="coordinator").status == capacity.STATUS_GRANTED
    assert capacity.admit(room, capacity.agent_key(room, 2), role="coordinator").status == capacity.STATUS_GRANTED
    blocked = capacity.admit(room, capacity.agent_key(room, 3), role="coordinator")
    assert blocked.status == capacity.STATUS_DEADLOCK
    assert blocked.reason == "control_wait"
    assert blocked.fallback == capacity.DEADLOCK_FALLBACK
    board = capacity.board_capacity(room)
    assert board["active"] == 2
    assert board["deadlocks"] >= 1

    # Control demand against busy workers preempts at a safe point.
    capacity.configure_room("roomp", _profile(active_sessions=2, control_reserve=1, verify_reserve=0, lead_reserve=0))
    assert capacity.admit("roomp", capacity.agent_key("roomp", 1), role="coder").status == capacity.STATUS_GRANTED
    assert capacity.admit("roomp", capacity.agent_key("roomp", 2), role="coder").status == capacity.STATUS_GRANTED
    ctrl = capacity.admit("roomp", capacity.agent_key("roomp", 3), role="coordinator")
    assert ctrl.status == capacity.STATUS_GRANTED
    assert capacity.board_capacity("roomp")["preemptions"] >= 1


def test_200_role_definitions_are_never_capped():
    capacity.configure_room("roomroles", _profile(active_sessions=8))
    room = "roomroles"
    for i in range(200):
        capacity.governor_for(room).define_role(f"custom_role_{i}", "worker")
    results = [
        capacity.admit(room, capacity.agent_key(room, i + 1), role=f"custom_role_{i}", context_budget=1_000)
        for i in range(200)
    ]
    assert sum(1 for r in results if r.status == capacity.STATUS_GRANTED) == 8
    assert sum(1 for r in results if r.status == capacity.STATUS_QUEUED) == 192
    assert not [r for r in results if r.status in (capacity.STATUS_CAPACITY_FULL, capacity.STATUS_FALLBACK)]
    assert capacity.governor_for(room).role_count >= 200


# --------------------------------------------------------------------------- #
# Lifecycle: park / unpark / retire / expire
# --------------------------------------------------------------------------- #


def test_release_park_unpark_retire_and_expire():
    capacity.configure_room("roomlc", _profile(active_sessions=2))
    room = "roomlc"
    a1, a2, a3 = (capacity.agent_key(room, n) for n in (1, 2, 3))
    assert capacity.admit(room, a1, role="coder").status == capacity.STATUS_GRANTED
    assert capacity.admit(room, a2, role="coder").status == capacity.STATUS_GRANTED
    assert capacity.admit(room, a3, role="coder").status == capacity.STATUS_QUEUED

    parked = capacity.release_agent(room, a1, mode="park")
    assert parked.status == capacity.STATUS_PARKED
    assert capacity.governor_for(room).state_of(a1) == capacity.PARKED
    assert capacity.board_capacity(room)["active"] == 1

    # Retry after the park: the queued request is re-evaluated and granted.
    granted = capacity.admit(room, a3, role="coder")
    assert granted.status == capacity.STATUS_GRANTED
    assert capacity.board_capacity(room)["active"] == 2

    # Waking the parked session needs a slot again; queue when full.
    assert capacity.attach_session(room, a1, session_id="sess-a1", role="coder").status == capacity.STATUS_QUEUED

    retired = capacity.release_agent(room, a2, mode="retire")
    assert retired.status == capacity.STATUS_RETIRED
    assert capacity.governor_for(room).state_of(a2) == ""

    # A crashed session's lease is reclaimed (never left holding a slot).
    expired = capacity.release_agent(room, a3, mode="expire")
    assert expired.status == capacity.STATUS_RETIRED
    board = capacity.board_capacity(room)
    assert board["active"] == 0
    # The woken a1 could not get a slot, so it waits in the queue (never parked
    # and never double-counted as active).
    assert board["parked"] == 0
    assert board["queued"] == 1
    assert capacity.governor_for(room).state_of(a1) == capacity.QUEUED

    # TTL sweep reclaims a lease whose session never stopped.
    capacity.configure_room("roomttl", _profile(active_sessions=2, lease_ttl_s=0.01))
    capacity.admit("roomttl", capacity.agent_key("roomttl", 1), role="coder")
    capacity.admit("roomttl", capacity.agent_key("roomttl", 2), role="coder")
    import time as _time

    _time.sleep(0.05)
    fresh = capacity.admit("roomttl", capacity.agent_key("roomttl", 3), role="coder")
    assert fresh.status == capacity.STATUS_GRANTED
    assert capacity.board_capacity("roomttl")["leases_expired"] >= 2


# --------------------------------------------------------------------------- #
# hive_spawn wiring
# --------------------------------------------------------------------------- #


def test_hive_spawn_skips_admission_when_capacity_is_unconfigured(cap_env):
    owner, scope_id, coord_session = "sess_uncfg_owner", "sc-uncfg", "sess_uncfg_coord"
    _bootstrap_coordinator(cap_env, owner, scope_id, coord_session)

    for i in range(6):
        spawned = _spawn(scope_id, f"w{i}", "coder", coord_session)
        assert spawned["ok"] is True and spawned["launched"] is True, spawned
        assert "capacity_queued" not in spawned

    gov = capacity.REGISTRY.peek(scope_id)
    assert gov is None or gov.configured is False
    assert gov is None or gov.active_count == 0
    assert capacity.board_capacity(scope_id)["configured"] is False


def test_hive_spawn_queues_at_capacity_and_control_preempts(cap_env):
    owner, scope_id, coord_session = "sess_cap_owner", "sc-cap", "sess_cap_coord"
    capacity.configure_room(scope_id, _profile(active_sessions=3, control_reserve=1, verify_reserve=0, lead_reserve=0))
    _bootstrap_coordinator(cap_env, owner, scope_id, coord_session)

    w1 = _spawn(scope_id, "w1", "coder", coord_session)
    w2 = _spawn(scope_id, "w2", "coder", coord_session)
    assert w1["ok"] is True and w1["launched"] is True, w1
    assert w2["ok"] is True and w2["launched"] is True, w2

    queued = _spawn(scope_id, "w3", "coder", coord_session)
    assert queued["ok"] is True, queued
    assert queued["launched"] is False
    assert queued["status"] == "queued"
    assert queued["queued"] is True
    assert queued["queue"] == "capacity"
    assert queued["position"] == 1
    assert queued["capacity_reason"] == "active_sessions_full"
    assert queued["capacity"]["active"] == 3
    assert queued["capacity"]["active_sessions"] == 3

    # The queued step exists (pending, no child) so the retry adopts it.
    step = _step_row(owner, scope_id, "w3")
    assert step is not None and step["status"] == "pending"
    packet = json.loads(step["work_packet_json"] or "{}")
    assert packet["capacity_queued"]["position"] == 1

    # Control reservation: a second coordinator preempts a worker instead of queueing.
    ctrl2 = _spawn(scope_id, "coordinator-2", "coordinator", coord_session)
    assert ctrl2["ok"] is True and ctrl2["launched"] is True, ctrl2
    board = capacity.board_capacity(scope_id)
    assert board["active"] == 3
    assert board["preemptions"] >= 1
    assert board["used_by_class"]["control"] == 2

    # Still no rejection anywhere: the queue holds one worker.
    assert board["queued"] == 1


def test_hive_spawn_context_above_current_profile_queues_and_above_all_falls_back(cap_env):
    owner, scope_id, coord_session = "sess_ctx_owner", "sc-ctx", "sess_ctx_coord"
    capacity.configure_room(scope_id, _profile(active_sessions=8))
    _bootstrap_coordinator(cap_env, owner, scope_id, coord_session)

    deep = _spawn(scope_id, "deep-reader", "researcher", coord_session, context_budget=100_000)
    assert deep["ok"] is True and deep["launched"] is False, deep
    assert deep["status"] == "queued"
    assert deep["capacity_reason"] == "profile_context_wait"
    assert deep["required_profile"] == "deep"

    huge = _spawn(scope_id, "huge-reader", "researcher", coord_session, context_budget=TOO_LARGE_CONTEXT)
    assert huge["ok"] is False
    assert huge["error_code"] == "capacity_fallback"
    assert "split" in (huge.get("fallback") or huge.get("error", "")).lower()
    assert huge["capacity"]["context_limit"] == 64_000
    # The over-size request holds nothing and never truncated its budget.
    assert capacity.governor_for(scope_id).queued_count == 1


def test_lifecycle_hooks_park_unpark_and_retire_the_logical_session(cap_env):
    owner, scope_id, coord_session = "sess_lc_owner", "sc-lc", "sess_lc_coord"
    capacity.configure_room(scope_id, _profile(active_sessions=2, control_reserve=1, verify_reserve=0, lead_reserve=0))
    _bootstrap_coordinator(cap_env, owner, scope_id, coord_session)

    spawned = _spawn(scope_id, "worker-lc", "coder", coord_session)
    assert spawned["ok"] is True and spawned["launched"] is True, spawned
    step = _step_row(owner, scope_id, "worker-lc")
    agent_id = capacity.agent_key(scope_id, step["step_id"])
    roster = _roster_row(owner, scope_id, "worker-lc")
    child = "sess_lc_worker"

    cap_env.ctx.hooks["subagent_start"](
        parent_session_id=coord_session,
        child_session_id=child,
        child_subagent_id=str(roster.get("subagent_id") or ""),
        child_role="coder",
        child_goal="do the work",
    )
    gov = capacity.governor_for(scope_id)
    assert gov.state_of(agent_id) == capacity.ACTIVE
    assert capacity.REGISTRY.agent_for(child) == (scope_id, agent_id)

    # Clean turn end -> logical park (slot released, session kept for a wake).
    cap_env.ctx.hooks["subagent_stop"](
        parent_session_id=coord_session,
        child_session_id=child,
        child_role="coder",
        child_status="completed",
        child_summary="done",
    )
    assert gov.state_of(agent_id) == capacity.PARKED
    assert capacity.board_capacity(scope_id)["active"] == 1

    # Wake -> unpark back into the active set.
    cap_env.ctx.hooks["subagent_start"](
        parent_session_id=coord_session,
        child_session_id=child,
        child_subagent_id=str(roster.get("subagent_id") or ""),
        child_role="coder",
        child_goal="continue",
    )
    assert gov.state_of(agent_id) == capacity.ACTIVE

    # Crash -> lease reclaimed (expire), never left holding a slot.
    cap_env.ctx.hooks["subagent_stop"](
        parent_session_id=coord_session,
        child_session_id=child,
        child_role="coder",
        child_status="error",
        child_summary="crashed",
    )
    assert gov.state_of(agent_id) == ""
    board = capacity.board_capacity(scope_id)
    assert board["active"] == 1
    assert board["queued"] == 0


# --------------------------------------------------------------------------- #
# Board contract
# --------------------------------------------------------------------------- #


def test_board_payload_exposes_capacity_object(cap_env):
    owner, scope_id, coord_session = "sess_bd_owner", "sc-bd", "sess_bd_coord"
    capacity.configure_room(scope_id, _profile(active_sessions=8))
    _bootstrap_coordinator(cap_env, owner, scope_id, coord_session)
    assert _spawn(scope_id, "bd-worker", "coder", coord_session)["launched"] is True

    db_file, conn = _conn_for(owner)
    try:
        payload, refused = board_state.payload_for(conn, swarm_ref=scope_id, viewer=owner)
    finally:
        bus.close_pooled(db_file)
    assert refused is False
    cap = payload["capacity"]
    for key in (
        "profile",
        "configured",
        "active",
        "decode_slots",
        "context_limit",
        "tps_class",
        "parked",
        "queued",
        "queued_by_context",
        "latency_class",
        "used_by_class",
        "preemptions",
        "wait_p95",
    ):
        assert key in cap, key
    assert cap["configured"] is True
    assert cap["profile"] == "wide"
    assert cap["decode_slots"] == 8
    assert cap["context_limit"] == 64_000
    assert cap["tps_class"] == "batch"
    assert cap["active"] >= 2
    assert cap["used_by_class"]["control"] == 1
    assert "capacity" in payload["slice_revs"]
    assert payload["slice_revs"]["capacity"]


def test_board_capacity_defaults_without_a_governor():
    board = capacity.board_capacity("never-seen-room")
    assert board["active"] == 0 and board["queued"] == 0 and board["parked"] == 0
    assert board["profile"] == ""
    assert board["configured"] is False
    assert board["latency_class"] == "nominal"
    assert board["queued_by_context"] == {"<=limit": 0, ">limit": 0, "unspecified": 0}
    assert set(board["used_by_class"]) == set(capacity.SLOT_CLASSES)
    assert board["wait_p95"] == 0.0
