"""v27 Wave 3.2 — cold-chat token diet (CTX-01/CTX-10 schema trim, FRIC-01 deferral + boot).

Pins the three properties that make the diet safe to keep:

1. Every tool, action, and property survives the trim, inside the token budgets.
2. Only ``hive_scope`` (the single cold entry door) is registered ``defer="never"``.
3. A cold chat with no partition DBs pays zero boot reconciliation SQLite opens.
"""

from __future__ import annotations

import json
from pathlib import Path

from _kit import load

init = load("__init__")
schemas = load("schemas")
runtime_state = load("runtime_state")

EXPECTED_HIVE_TOOLS = {
    "hive_submit",
    "hive_inbox",
    "hive_post",
    "hive_memory",
    "hive_artifact",
    "hive_task",
    "hive_review",
    "hive_scope",
    "hive_spawn",
}

# Property counts before the diet: the trim removes prose, never a property.
EXPECTED_PROP_COUNTS = {
    "hive_submit": 20,  # v0.36.0: +resolved_falsifiers
    "hive_post": 12,
    "hive_inbox": 11,
    "hive_memory": 16,
    "hive_artifact": 19,
    "hive_task": 25,
    "hive_review": 18,
    "hive_scope": 25,  # v35.2: 25 core props (strict MICRO <= FULL within cold-chat diet)
    "hive_spawn": 20,  # v33.0: +review_paths
}

# Actions honoured by handlers; a trim may never drop one.
EXPECTED_ACTIONS = {
    "hive_memory": {
        "query", "put", "verify", "dispute", "retract", "list", "get", "read", "search",
        "set", "add", "store", "write", "delete", "remove",
    },
    "hive_artifact": {"publish", "list", "fetch", "get", "slice", "annotate"},
    "hive_task": {
        "dag", "claim", "split", "plan_steps", "cancel", "reparent",
        "skip", "requeue", "lease", "checkpoint", "adopt_winner",
        "pause_step", "resume_step", "request_helper",
    },
    "hive_review": {"open", "critique", "commit", "vote", "resolve", "status"},
    "hive_scope": {
        "status", "list", "retire", "cancel", "open", "launch", "resize", "close",
        "reopen", "suspend", "resume", "fork", "integrate",
        "budget", "limits", "set_limits", "unfreeze", "config", "plugin_config",
        "inspect", "step_control", "member_control",
        "campaign_open", "campaign_status", "campaign_next_epoch", "campaign_pause", "campaign_resume",
        "backlog_add", "backlog_list", "audit_verify", "approvals_list",
        "approval_resolve", "ack_root_changes", "history", "inspect_archive", "capabilities",
    },
}


class _BaseCtx:
    """Shared registration surface for the host fakes below."""

    def __init__(self):
        self.config: dict = {}
        self.tools: list[dict] = []
        self.hooks: dict[str, object] = {}
        self.commands: dict[str, dict] = {}
        self.skills: dict[str, object] = {}
        self.prompt_sections: dict[str, object] = {}
        self.delegation_providers: list[object] = []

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


class _ModernPluginCtx(_BaseCtx):
    """Host whose ``register_tool`` accepts the generic ``defer`` keyword."""

    def register_tool(self, *, name, toolset, schema, handler, defer="auto"):
        self.tools.append(
            {"name": name, "toolset": toolset, "schema": schema, "handler": handler, "defer": defer}
        )


class _LegacyPluginCtx(_BaseCtx):
    """Stock host: ``register_tool`` has no ``defer`` parameter."""

    def register_tool(self, *, name, toolset, schema, handler):
        self.tools.append({"name": name, "toolset": toolset, "schema": schema, "handler": handler})


# ── 1. Schema diet keeps every action/property inside budget ──────────────────
def test_cold_chat_schema_budget_preserves_every_action_and_property():
    by_name = {s["name"]: s for s in schemas.ALL_SCHEMAS}
    assert set(by_name) == EXPECTED_HIVE_TOOLS
    assert len(schemas.ALL_SCHEMAS) == 9

    all_chars = len(json.dumps(schemas.ALL_SCHEMAS))
    leaf_chars = len(json.dumps(schemas.LEAF_SCHEMAS))
    # Ceiling raised by 400 chars in Wave 3.4 for two genuinely new capabilities, not prose:
    # TOPO-07 ``pause_step``/``resume_step`` actions on hive_task and TOPO-10's ``workflow``
    # property on hive_scope. The token ceilings below are the real cold-chat contract and did
    # not move; a further bump needs a new capability to justify it.
    # Ceiling raised by 1,200 chars in Wave 29.3 for the Primary-led launch contract on
    # hive_scope (needs_coordinator, topology, orchestration_mode, pin_sources,
    # pin_budget_chars, steps) plus the step-level persona/spec_sections/depends_on_indices/
    # evidence_cmd fields; token ceilings remain unchanged.
    # v31 Cut 2: hive_scope is slimmed to its 9 LLM-facing core properties (the other legacy kwargs
    # are still parsed by the handler, Loose-In). Property counts below are the new contract.
    assert all_chars <= 14_000, f"ALL_SCHEMAS diet regressed: {all_chars} chars"
    assert all_chars / 4.0 <= 4600, f"ALL_SCHEMAS exceeds 4,600 tok: {all_chars / 4.0:.1f}"
    assert leaf_chars / 4.0 <= 500, f"swarm-leaf exceeds 500 tok: {leaf_chars / 4.0:.1f}"

    for name, expected in EXPECTED_PROP_COUNTS.items():
        props = by_name[name]["parameters"]["properties"]
        assert len(props) == expected, f"{name} lost properties: {sorted(props)}"
        # Every property is still machine-describable (type, union, or prose).
        for prop_name, spec in props.items():
            assert ("type" in spec or "anyOf" in spec or "description" in spec), f"{name}.{prop_name}"

    for name, actions in EXPECTED_ACTIONS.items():
        declared = set(by_name[name]["parameters"]["properties"]["action"]["enum"])
        assert declared == actions, f"{name} lost actions: {sorted(actions - declared)}"


def test_cold_chat_schema_preconditions_still_hold():
    """The pre-existing budget/parity contract stays satisfied by the trimmed schemas."""
    for schema in schemas.ALL_SCHEMAS:
        params = schema["parameters"]
        assert params["type"] == "object"
        assert params.get("additionalProperties") is not False
        for req in params.get("required", []):
            assert req in params["properties"]
    assert schemas.HIVE_SUBMIT["parameters"]["required"] == []
    assert schemas.HIVE_TASK["parameters"]["properties"]["step_id"]["minimum"] == 1
    assert schemas.HIVE_TASK["parameters"]["properties"]["wait_timeout_s"]["minimum"] >= 1
    assert schemas.HIVE_POST["parameters"]["properties"]["kind"]["enum"] == [
        "info", "need_decision", "verdict", "steer",
    ]
    assert schemas.HIVE_SCOPE["parameters"]["properties"]["mode"]["enum"] == [
        "bounded", "metric", "overnight",
    ]
    assert schemas.HIVE_SCOPE["parameters"]["required"] == ["action"]
    spawn_worker_props = schemas.HIVE_SPAWN["parameters"]["properties"]["workers"]["items"]["properties"]
    assert spawn_worker_props["role"]["enum"] == schemas._ROLES_ENUM


# ── 2. Deferral: only the cold entry door stays eager ────────────────────────
def test_register_keeps_only_hive_scope_eager_when_host_supports_defer(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    ctx = _ModernPluginCtx()
    init.register(ctx)

    by_name = {t["name"]: t for t in ctx.tools}
    assert set(by_name) == EXPECTED_HIVE_TOOLS
    assert init.EAGER_HIVE_TOOL_NAMES == frozenset({"hive_scope"})
    assert by_name["hive_scope"]["defer"] == "never"
    deferred = {n for n, t in by_name.items() if t["defer"] != "never"}
    assert deferred == EXPECTED_HIVE_TOOLS - {"hive_scope"}, sorted(deferred)
    # Deferred tools stay on the host default; the plugin never marks them eager.
    for name in deferred:
        assert by_name[name]["defer"] == "auto", name


def test_register_still_registers_all_nine_on_legacy_host(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    ctx = _LegacyPluginCtx()
    init.register(ctx)

    assert {t["name"] for t in ctx.tools} == EXPECTED_HIVE_TOOLS
    for entry in ctx.tools:
        assert "defer" not in entry


# ── 3. Cold boot: no partition DBs -> no reconciliation SQLite opens ─────────
def _partition_db(home: Path) -> Path:
    """Create an (empty) owner partition DB the way a real swarm leaves one behind."""
    part = home / "plugin-data" / "swarm-bus" / "sessions" / "sess_deadbeef0000" / "swarm.db"
    part.parent.mkdir(parents=True, exist_ok=True)
    part.touch()
    return part


def test_cold_boot_skips_reconcile_when_no_partition_dbs(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)
    monkeypatch.delenv("HERMES_SWARM_DB", raising=False)

    calls: list[object] = []
    monkeypatch.setattr(runtime_state, "_reconcile_on_boot", lambda *a, **k: calls.append(1) or 0)

    assert init._cold_boot_has_bus_state() is False
    init.register(_ModernPluginCtx())

    assert calls == [], "a cold chat with no partitions must not open the bus to reconcile"
    leftovers = sorted(p.name for p in home.rglob("*.db"))
    assert leftovers == [], f"cold boot created bus files: {leftovers}"


def test_cold_boot_reconciles_when_a_partition_db_exists(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)
    monkeypatch.delenv("HERMES_SWARM_DB", raising=False)
    _partition_db(home)

    calls: list[object] = []
    monkeypatch.setattr(runtime_state, "_reconcile_on_boot", lambda *a, **k: calls.append(1) or 0)

    assert init._cold_boot_has_bus_state() is True
    init.register(_ModernPluginCtx())

    assert calls == [1], "an existing partition DB must still be reconciled on boot"


def test_cold_boot_reconciles_under_explicit_db_override(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_SWARM_DB_PATH", str(tmp_path / "single.db"))

    calls: list[object] = []
    monkeypatch.setattr(runtime_state, "_reconcile_on_boot", lambda *a, **k: calls.append(1) or 0)

    assert init._cold_boot_has_bus_state() is True
    init.register(_ModernPluginCtx())

    assert calls == [1]
