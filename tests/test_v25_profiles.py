"""V25 profile ladder: presets P3…P128, config key, and advisory spawn validation.

These tests pin the **profile preset registry** (``_bus/profiles.py``) and the
plugin wiring around it:

* the ladder is complete, internally consistent, and its seat counts match the
  documented presets;
* every preset supplies seat composition, reporting lines, the mail/escalation
  ladder, verification mode, worktree/campaign defaults and a default UI surface;
* the ``profile`` config key is mirrored in ``plugin.yaml`` / policies /
  runtime_state with ``P5`` as the default, and an invalid value degrades to the
  default instead of breaking the swarm;
* ``hive_spawn`` reports the preset advisory for the requested role(s) but never
  rejects a custom role and never caps the number of lanes.

No host capacity or engine numbers are asserted here: profiles are plugin design,
and the host reports its own limits through ``_bus/capacity.py``.
"""

from __future__ import annotations

import contextlib
import json
from pathlib import Path

import pytest

import yaml

from _kit import PLUGIN_DIR, load

profiles = load("_bus.profiles")
policies = load("policies")
runtime_state = load("runtime_state")
hooks_config = load("_hooks.config")

init = load("__init__")
bus = load("bus")
tools = load("tools")
loop_driver = load("loop_driver")
watchdog = load("watchdog")
capacity = load("_bus.capacity")

EXPECTED_SEATS = {
    "P3": 3,
    "P5": 5,
    "P7": 7,
    "P9": 9,
    "P12": 12,
    "P16": 16,
    "P24": 24,
    "P32": 32,
    "P48": 48,
    "P64": 64,
    "P128": 128,
}

SEAT_ROLES = {"primary", "coordinator", "chief_of_staff", "division_coordinator", "program_office", "lead", "worker", "builder", "verifier"}


# --------------------------------------------------------------------------- #
# Minimal host-shaped context (same shape the capacity integration test uses)
# --------------------------------------------------------------------------- #


class _Ctx:
    def __init__(self, cwd: Path, config: dict | None = None) -> None:
        self._cwd = str(cwd)
        self.config = dict(config or {"claims_enforce": "refuse"})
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
        self.injected.append((session_key, content))
        return True

    def dispatch_tool(self, name, args=None, *, session_id=""):
        payload = dict(args or {})
        self._seq += 1
        seq = self._seq
        if name == "delegate_task":
            return json.dumps({"ok": True, "subagent_id": f"prof-sa-{seq}"})
        if name in tools.TOOL_HANDLERS:
            return tools.TOOL_HANDLERS[name](payload, session_id=session_id)
        return json.dumps({"ok": False, "error": f"unknown tool {name}"})


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)
    monkeypatch.delenv(capacity.CAPACITY_ENV_JSON, raising=False)
    ws = tmp_path / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(ws)

    capacity.reset_capacity()
    loop_driver.reset_runtime_for_start()
    ctx = _Ctx(cwd=ws, config={"claims_enforce": "refuse", "activation_mode": "dynamic", "profile": "P5"})
    init.register(ctx)
    tools.set_ctx(ctx)
    watchdog.set_plugin_ctx(ctx)
    try:
        yield ctx
    finally:
        with contextlib.suppress(Exception):
            watchdog.stop(timeout_s=1.0)
        capacity.reset_capacity()
        loop_driver.shutdown_runtime()
        loop_driver.reset_runtime_for_start()
        tools.set_ctx(None)


def _open_scope(owner: str, scope_id: str) -> None:
    opened = json.loads(tools.hive_scope({"action": "open", "scope_id": scope_id, "goal": "profile test"}, session_id=owner))
    assert opened["ok"] is True, opened


def _spawn(scope_id: str, name: str, role: str, session_id: str, **extra) -> dict:
    args = {"scope_id": scope_id, "name": name, "role": role, "brief": f"{name} works on {scope_id}", **extra}
    return json.loads(tools.hive_spawn(args, session_id=session_id))


def _bootstrap(owner: str, scope_id: str) -> str:
    coord_session = f"{owner}-coord"
    _open_scope(owner, scope_id)
    coord = _spawn(scope_id, "coordinator", "coordinator", owner)
    assert coord["ok"] is True, coord
    db_file = bus.db_path_for_owner(owner)
    conn = bus.connect(db_file)
    try:
        row = dict(
            conn.execute(
                "SELECT * FROM roster WHERE scope_id=? AND lower(COALESCE(role_name,''))='coordinator' "
                "ORDER BY started_ts DESC LIMIT 1",
                (scope_id,),
            ).fetchone()
        )
    finally:
        bus.close_pooled(db_file)
    ctx = tools.get_ctx()
    ctx.hooks["subagent_start"](
        parent_session_id=owner,
        child_session_id=coord_session,
        child_subagent_id=str(row.get("subagent_id") or ""),
        child_role="coordinator",
        child_goal="coordinate",
    )
    return coord_session


# --------------------------------------------------------------------------- #
# The ladder
# --------------------------------------------------------------------------- #


def test_ladder_is_complete_and_seat_counts_match() -> None:
    assert isinstance(profiles.PROFILE_NAMES, tuple)
    assert profiles.PROFILE_NAMES == tuple(EXPECTED_SEATS)
    assert profiles.DEFAULT_PROFILE == "P5"
    assert set(profiles.PROFILES) == set(EXPECTED_SEATS)
    assert profiles.PROFILE_SEATS == EXPECTED_SEATS

    for name in profiles.PROFILE_NAMES:
        preset = profiles.PROFILES[name]
        assert preset.name == name
        assert preset.seats == EXPECTED_SEATS[name], name
        assert preset.seats == sum(seat.count for seat in preset.composition), name
        assert preset.seats_by_class and sum(preset.seats_by_class.values()) == preset.seats


def test_every_preset_supplies_the_full_preset_contract() -> None:
    for name in profiles.PROFILE_NAMES:
        spec = profiles.profile_spec(name)
        assert spec["valid"] is True and spec["fallback"] is False
        assert spec["seats"] == EXPECTED_SEATS[name]
        assert [row["role"] for row in spec["composition"]]
        assert spec["reporting_lines"], name
        assert spec["mail"]["topology"] and spec["mail"]["owner_wake"] == "primary_only"
        assert spec["escalation"], name
        assert spec["verification"]["independent"] is True
        assert spec["verification"]["verifiers"] >= 1
        assert spec["worktrees"] in {"optional", "required_code", "required"}
        assert spec["campaigns"] in {"off", "optional", "on"}
        assert spec["ui"]["surface"] and spec["ui"]["panels"]
        assert spec["best_for"]
        # Profiles describe plugin design only — no host/engine numbers ride along.
        assert "decode_slots" not in spec and "context_limit" not in spec and "model" not in spec
        assert spec["caps_roles"] is False


def test_reporting_lines_resolve_to_real_seats() -> None:
    for name in profiles.PROFILE_NAMES:
        preset = profiles.PROFILES[name]
        roles = set(preset.roles)
        for role, parent in preset.reporting_lines.items():
            assert role in SEAT_ROLES, (name, role)
            assert parent in roles, (name, role, parent)
        # Only the primary is a root; every other seat reports somewhere.
        roots = [seat.role for seat in preset.composition if not seat.reports_to]
        assert roots == ["primary"], (name, roots)


def test_ladder_layers_appear_in_order() -> None:
    def has(name: str, role: str) -> bool:
        return role in profiles.PROFILES[name].roles

    # P3 is flat: no coordinator, no lead.
    assert not has("P3", "coordinator") and not has("P3", "lead")
    # P5 adds a coordinator hub; P7 adds the lead layer.
    assert has("P5", "coordinator") and not has("P5", "lead")
    for name in ("P7", "P9"):
        assert has(name, "lead") and not has(name, "chief_of_staff")
    # P12+ adds a chief of staff; P24+ adds divisions; P48+ adds the program office.
    assert has("P12", "chief_of_staff") and not has("P12", "division_coordinator")
    for name in ("P24", "P32", "P48", "P64", "P128"):
        assert has(name, "division_coordinator"), name
    assert has("P24", "program_office")
    assert has("P48", "program_office") and has("P128", "program_office")


def test_verification_and_worktree_dials_follow_the_doc() -> None:
    assert profiles.PROFILES["P3"].verification["verifiers"] == 1
    assert profiles.PROFILES["P5"].verification["verifiers"] == 1
    assert profiles.PROFILES["P12"].verification["verifiers"] == 2
    assert profiles.PROFILES["P12"].verification["dual_high_risk"] is True
    assert profiles.PROFILES["P128"].verification["verifiers"] == 23

    assert profiles.PROFILES["P3"].worktrees == "optional"
    assert profiles.PROFILES["P5"].worktrees == "optional"
    assert profiles.PROFILES["P7"].worktrees == "required_code"
    for name in ("P9", "P12", "P16", "P24", "P32", "P48", "P64", "P128"):
        assert profiles.PROFILES[name].worktrees == "required", name

    assert profiles.PROFILES["P3"].campaigns == "off"
    assert profiles.PROFILES["P5"].campaigns == "off"
    assert profiles.PROFILES["P7"].campaigns == "optional"
    for name in ("P9", "P12", "P16", "P24", "P32", "P48", "P64", "P128"):
        assert profiles.PROFILES[name].campaigns == "on", name


def test_escalation_ends_at_human_and_only_primary_wakes_the_owner() -> None:
    for name in profiles.PROFILE_NAMES:
        ladder = profiles.PROFILES[name].escalation
        assert ladder[-1]["seat"] == "human", name
        assert [row["level"] for row in ladder] == sorted(row["level"] for row in ladder), name
        wakers = [row["seat"] for row in ladder if row["wake_human"]]
        assert wakers == ["primary"], (name, wakers)
        for row in ladder:
            if row["seat"] != "primary":
                assert row["wake_human"] is False, (name, row)


def test_profile_spec_api_is_fail_safe_and_accepts_host_spellings() -> None:
    assert profiles.normalise_profile("p5") == "P5"
    assert profiles.normalise_profile(" 5 ") == "P5"
    assert profiles.normalise_profile(7) == "P7"
    assert profiles.normalise_profile("squad") == "P5"
    assert profiles.normalise_profile("Studio") == "P12"
    assert profiles.normalise_profile("P6") == ""

    assert profiles.is_valid_profile("P128") is True
    assert profiles.is_valid_profile("P6") is False
    assert profiles.resolve_profile("nope").name == "P5"

    fallback = profiles.profile_spec("P6")
    assert fallback["name"] == "P5" and fallback["fallback"] is True and fallback["valid"] is False
    assert fallback["requested"] == "P6"
    with pytest.raises(ValueError):
        profiles.profile_spec("P6", strict=True)

    assert [spec["name"] for spec in profiles.list_profiles()] == list(profiles.PROFILE_NAMES)
    assert profiles.profile_for_seats(1).name == "P3"
    assert profiles.profile_for_seats(6).name == "P7"
    assert profiles.profile_for_seats(999).name == "P128"


def test_validate_profile_config_never_raises() -> None:
    assert profiles.validate_profile_config("P5") == (True, "")
    assert profiles.validate_profile_config("p12") == (True, "")
    assert profiles.validate_profile_config(None)[0] is True
    assert profiles.validate_profile_config("")[0] is True
    ok, reason = profiles.validate_profile_config("P6")
    assert ok is False and "P6" in reason and "P5" in reason
    assert profiles.validate_profile_config(True)[0] is False


def test_validate_seats_is_advisory_never_a_cap() -> None:
    within = profiles.validate_seats("P5", ["coordinator", "coder", "verifier"])
    assert within["within_preset"] is True
    assert within["caps_roles"] is False

    # A role the preset does not carry is custom, not an error.
    custom = profiles.validate_seats("P3", ["coordinator"])
    assert custom["custom_roles"] == ["coordinator"]
    assert custom["overage"] == {}
    assert custom["caps_roles"] is False

    # More lanes than the preset composition is an overage, not a refusal.
    over = profiles.validate_seats("P3", ["coder", "coder", "verifier"])
    assert over["overage"] == {"builder": {"requested": 2, "preset": 1}}
    assert over["within_preset"] is False
    assert "not a cap" in over["note"]


# --------------------------------------------------------------------------- #
# Config key: plugin.yaml ↔ policies ↔ runtime_state
# --------------------------------------------------------------------------- #


def test_profile_config_key_is_in_lockstep_across_manifest_and_defaults() -> None:
    manifest = yaml.safe_load((PLUGIN_DIR / "plugin.yaml").read_text(encoding="utf-8"))
    schema = manifest.get("config_schema") or {}
    assert "profile" in schema
    spec = schema["profile"]
    assert spec["type"] == "string"
    assert spec["default"] == profiles.DEFAULT_PROFILE == "P5"
    # ``auto`` is advertised first and the ladder follows in canonical order.
    assert profiles.AUTO_PROFILE == "auto"
    assert tuple(spec["choices"]) == (profiles.AUTO_PROFILE, *profiles.PROFILE_NAMES)
    assert list(spec["choices"]) == [profiles.AUTO_PROFILE, *profiles.PROFILE_NAMES]
    assert profiles.validate_profile_config(profiles.AUTO_PROFILE)[0] is True

    assert policies.CONFIG_DEFAULTS["profile"] == "P5"
    assert tuple(policies.CONFIG_CHOICES["profile"]) == (profiles.AUTO_PROFILE, *profiles.PROFILE_NAMES)
    assert runtime_state._RUNTIME_CONFIG_DEFAULTS["profile"] == "P5"
    assert runtime_state._RUNTIME_CONFIG_DEFAULTS["profile"] == spec["default"]


def test_config_auto_profile_is_advertised_and_kept_raw_for_the_launch(tmp_path, monkeypatch) -> None:
    """``profile: auto`` survives config reading; the launch sizes the team from it."""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    ctx = _Ctx(cwd=tmp_path, config={"claims_enforce": "refuse", "profile": profiles.AUTO_PROFILE})
    hooks_config._apply_config(ctx)
    # The host config is never rewritten: the launch reads the raw value and estimates.
    assert ctx.get_config("profile") == profiles.AUTO_PROFILE
    assert ctx.get_config("profile", None) == profiles.AUTO_PROFILE
    assert profiles.is_auto_profile(ctx.get_config("profile")) is True
    # The registered config schema accepts it, so the host keeps it too.
    manifest = yaml.safe_load((PLUGIN_DIR / "plugin.yaml").read_text(encoding="utf-8"))
    assert profiles.AUTO_PROFILE in manifest["config_schema"]["profile"]["choices"]


def test_config_apply_keeps_the_auto_profile_in_runtime_config(tmp_path, monkeypatch) -> None:
    """Regression: ``profile: auto`` must reach ``RUNTIME_CONFIG`` as ``auto``.

    The launch path reads the raw host config, but ``/swarm status`` and the elastic
    resize/oracle paths read ``RUNTIME_CONFIG['profile']``. That layer used to uppercase
    and ``P``-prefix the value, recording ``P5`` (via ``PAUTO``) for an ``auto`` config.
    """
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    # The local fallback token and the preset registry's constant agree.
    assert hooks_config.AUTO_PROFILE == profiles.AUTO_PROFILE
    ctx = _Ctx(cwd=tmp_path, config={"claims_enforce": "refuse", "profile": profiles.AUTO_PROFILE})
    hooks_config._apply_config(ctx)
    assert runtime_state.get_runtime_config()["profile"] == "auto"
    assert runtime_state.get_runtime_config()["profile"] == profiles.AUTO_PROFILE
    assert profiles.is_auto_profile(runtime_state.get_runtime_config()["profile"]) is True

    # Other spellings of the same intent collapse onto the canonical token.
    for spelling in (" AUTO ", "Auto", "elastic"):
        ctx.config["profile"] = spelling
        hooks_config._apply_config(ctx)
        assert runtime_state.get_runtime_config()["profile"] == profiles.AUTO_PROFILE, spelling

    # Presets keep normalising exactly as before…
    ctx.config["profile"] = "7"
    hooks_config._apply_config(ctx)
    assert runtime_state.get_runtime_config()["profile"] == "P7"
    ctx.config["profile"] = "p12"
    hooks_config._apply_config(ctx)
    assert runtime_state.get_runtime_config()["profile"] == "P12"
    # …and an unknown value still degrades to the default preset.
    ctx.config["profile"] = "P6"
    hooks_config._apply_config(ctx)
    assert runtime_state.get_runtime_config()["profile"] == profiles.DEFAULT_PROFILE


def test_config_apply_normalises_profile_and_degrades_unknown(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    ctx = _Ctx(cwd=tmp_path, config={"claims_enforce": "refuse", "profile": "7"})
    hooks_config._apply_config(ctx)
    assert runtime_state.get_runtime_config()["profile"] == "P7"

    ctx.config["profile"] = "P12"
    hooks_config._apply_config(ctx)
    assert runtime_state.get_runtime_config()["profile"] == "P12"

    ctx.config["profile"] = "P6"
    hooks_config._apply_config(ctx)
    assert runtime_state.get_runtime_config()["profile"] == "P5"


# --------------------------------------------------------------------------- #
# hive_spawn: advisory seat validation only
# --------------------------------------------------------------------------- #


def test_hive_spawn_reports_preset_advisory_and_never_caps_lanes(env) -> None:
    owner, scope_id = "sess_prof_owner", "sc-prof"
    coord_session = _bootstrap(owner, scope_id)

    # P5 defaults to two worker seats; six lanes must still spawn (preset ≠ cap).
    for i in range(6):
        spawned = _spawn(scope_id, f"w{i}", "coder", coord_session)
        assert spawned["ok"] is True and spawned["launched"] is True, spawned
        advisory = spawned["profile"]
        assert advisory["name"] == "P5"
        assert advisory["seats"] == 5
        assert advisory["seat_known"] is True
        assert advisory["seat"]["slot_class"] == "worker"
        assert advisory["seat"]["reports_to"] == "coordinator"
        assert advisory["caps_roles"] is False
        assert "custom_roles" in advisory and "overage" in advisory


def test_hive_spawn_accepts_a_custom_seat_without_rejecting(env) -> None:
    owner, scope_id = "sess_prof_custom", "sc-prof-custom"
    env.config["profile"] = "P3"
    hooks_config._apply_config(env)
    assert runtime_state.get_runtime_config()["profile"] == "P3"

    # P3 has no coordinator seat: the spawn still succeeds, reported as custom.
    _open_scope(owner, scope_id)
    coord = _spawn(scope_id, "coordinator", "coordinator", owner)
    assert coord["ok"] is True and coord["launched"] is True, coord
    assert coord["profile"]["name"] == "P3"
    assert coord["profile"]["seat_known"] is False
    assert coord["profile"]["custom_roles"] == ["coordinator"]
    assert coord["profile"]["caps_roles"] is False
    assert "not a cap" in coord["profile"]["note"]


def test_profile_check_helper_reads_the_live_config(env) -> None:
    assert tools._profile_check(["coder"])["name"] == "P5"
    env.config["profile"] = "P16"
    hooks_config._apply_config(env)
    wave = tools._profile_check(["lead", "coder", "coder", "verifier"])
    assert wave["name"] == "P16"
    assert wave["requested"] == 4
    assert wave["within_preset"] is True
    huge = tools._profile_check(["coder"] * 20)
    assert huge["overage"]["worker"] == {"requested": 20, "preset": 8}
    assert huge["caps_roles"] is False
