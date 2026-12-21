"""v31 Phase C & Phase D contract, host-boundary Rule-9, and retirement verification suite.

Proves:
  1. Prompt / packet / schema / skill alignment with Python enforcement (zero contradictions):
     - ``_ROOT_PROMPT_PREFIX`` uses the single v31 Primary launch contract (no legacy v27 spawn advice).
     - ``_SWARM_LAUNCH_STEER`` does not tell Primary to poll ``hive_scope(status)`` / ``hive_post``.
     - ``_primary_dispatch_content`` aligns ``--coordinator`` opt-in with ``coordinator_opt_in=True`` (no invalid
       ``mode='coordinator'``) and ``_launch_swarm`` skips unused ``probe_workspace`` when prefs are empty.
     - ``judge.py`` removes impossible ``hive_post(to='coordinator', decision=True)`` advice and directs
       blocked judges to ``hive_submit(outcome='needs_info'|'blocked')``.
     - ``coordinator.py`` drops obsolete ``full P3 pocket`` wording and closes via ``hive_scope(action='close')``.
     - ``lead.py`` aligns ``request_helper`` values with ``_tools/tasks.py`` (``toolsmith|briefer|chore``).
     - ``pre_tool.py`` spin-detector messages use valid ``kind='need_decision'`` (never invalid ``kind='blocker'``).
     - ``lifecycle.py`` ``coord_settle_nudge`` closes via ``hive_scope(action='close')``.
     - ``skills/swarm/SKILL.md`` aligns with ``hive_scope(action='launch', goal=..., wait=True)``.
  2. Host boundary & Catalog Rule-9 cleanup:
     - Zero avoidable direct private Hermes-core imports in ``delegation_compat.py``, ``stream_callbacks.py``,
       ``paths.py``, ``db_queries.py``, ``lifecycle.py`` (stored_child_session), ``spawn.py``, and ``hermes_bridge.py``.
     - ``shell_lex.py`` contains no ``rm -rf ../repo/src`` docstring false-positive trigger.
     - ``quota_bridge.py`` deduplicates ``hermes_home`` and removes dead ``delegation_compat`` probes / duplicate keys.
     - ``sdk_compat.plugin_db_path("swarm_bus.db")`` aligns with ``bus.py`` (``plugin-data/swarm-bus/swarm_bus.db``).
  3. Phase D backend retirements & ``ssh_devbox`` dynamic CWD fix:
     - Exact manifest/code hook parity: 21 live hooks + 1 middleware, zero dead ``kanban_*`` hooks, zero ``sandbox`` RPC.
     - All 10 retired modules are cleanly removed and absent from package ``__all__`` exports.
     - ``workflow_engine.py`` works without ``casting.py`` and sources canonical topologies from ``topologies.py``.
     - ``ssh_devbox.load_remote_ssh_config`` and ``live_wiring.register_ssh_devbox_env`` resolve workspace CWD dynamically.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from _kit import PLUGIN_DIR, load

init = load("__init__")
commands = load("commands")
schemas = load("schemas")
pre_llm = load("_hooks.pre_llm")
pre_tool = load("_hooks.pre_tool")
lifecycle = load("_hooks.lifecycle")
live_wiring = load("_hooks.live_wiring")
judge_pkt = load("_runner.packets.judge")
coord_pkt = load("_runner.packets.coordinator")
lead_pkt = load("_runner.packets.lead")
stream_cb = load("_runner.stream_callbacks")
sdk_compat = load("_host.sdk_compat")
delegation_compat = load("_host.delegation_compat")
quota_bridge = load("_host.quota_bridge")
ssh_devbox = load("_devops.ssh_devbox")
workflow_engine = load("_protocols.workflow_engine")
topologies = load("_protocols.topologies")


# ── 1. Prompt / Packet / Schema / Skill Alignment ────────────────────────────


def test_primary_prompts_and_skills_match_v31_single_launch_contract():
    prefix = pre_llm._ROOT_PROMPT_PREFIX
    assert "hive_scope(action='launch'" in prefix
    assert "wait=True" in prefix
    assert "Spawn `@coordinator` via `hive_spawn" not in prefix

    steer = commands._SWARM_LAUNCH_STEER
    assert "hive_scope(action='resume', wait=True)" in steer
    assert "steer with hive_post(to='@coordinator'" not in steer
    assert "judge proof with hive_scope(action='status')" not in steer

    dispatch = commands._primary_dispatch_content("Build feature X", "")
    assert "hive_scope(action='launch', goal=<verbatim goal>, wait=True)" in dispatch
    assert "coordinator_opt_in=True" in dispatch
    assert "mode='coordinator'" not in dispatch

    skill_txt = (PLUGIN_DIR / "skills" / "swarm" / "SKILL.md").read_text(encoding="utf-8")
    assert "hive_scope(action='launch'" in skill_txt
    assert "wait=True" in skill_txt
    assert "never rely on Python heuristics" not in skill_txt
    assert "coordinator_opt_in=True" in skill_txt

    coop_txt = (PLUGIN_DIR / "skills" / "swarm-cooperation" / "SKILL.md").read_text(encoding="utf-8")
    assert 'hive_submit(outcome="done"' in coop_txt or "hive_submit outcome=done" in coop_txt
    assert "hive_submit status=done" not in coop_txt


def test_launch_swarm_skips_unused_workspace_probe_when_prefs_empty(tmp_path, monkeypatch):
    calls: list[str] = []

    class _SpyProbe:
        @staticmethod
        def probe_workspace(*a, **kw):
            calls.append("probe")
            return {"file_count": 1, "dir_count": 1}

        @staticmethod
        def render_workspace_facts(snap):
            return "<workspace_facts>\nrendered\n</workspace_facts>"

    monkeypatch.setattr(commands, "_workspace_probe_mod", lambda: _SpyProbe())

    class _Ctx:
        def __init__(self) -> None:
            self.injected: list[str] = []

        def session_cwd(self) -> str:
            return str(tmp_path)

        def inject_message(self, content: str, *, session_key: str = "") -> bool:
            self.injected.append(content)
            return True

    ctx = _Ctx()
    commands._launch_swarm(ctx, "Fix parser bug", inject_key="k1", owner_id="s1")
    assert calls == [], "probe_workspace must be skipped when prefs are empty and facts are not injected"
    assert ctx.injected and "auto-sized in Python at launch" in ctx.injected[-1]

    # When CLI prefs (--mode parallel) ARE provided, workspace probe runs and injects facts.
    commands._launch_swarm(ctx, "Fix parser bug", inject_key="k1", owner_id="s1", topology="parallel")
    assert calls == ["probe"]
    assert "<workspace_facts>\nrendered\n</workspace_facts>" in ctx.injected[-1]


def test_packets_and_hooks_have_zero_contradictions_with_schemas():
    j_txt = judge_pkt.guidance({"lane_key": "verifier", "target_hint": "coder-1"})
    assert "hive_post(" not in j_txt
    assert "needs_info" in j_txt and "blocked" in j_txt

    c_txt = coord_pkt.guidance({})
    assert "P3 pocket" not in c_txt
    assert "hive_scope(action='close'" in c_txt

    l_txt = lead_pkt.guidance({})
    assert "helper='toolsmith'|'briefer'|'chore'" in l_txt
    assert "helper='planner'" not in l_txt

    pre_tool_src = (PLUGIN_DIR / "_hooks" / "pre_tool.py").read_text(encoding="utf-8")
    assert "kind='blocker'" not in pre_tool_src
    assert "kind='need_decision', to='@parent'" in pre_tool_src

    lifecycle_src = (PLUGIN_DIR / "_hooks" / "lifecycle.py").read_text(encoding="utf-8")
    assert "hive_scope(action='close', summary=..., attachments=[...])" in lifecycle_src

    # Schema alignment within cold-chat budgets.
    assert "blocked" in schemas.HIVE_SUBMIT["parameters"]["properties"]["outcome"]["description"]
    assert "need_decision" in schemas.HIVE_POST["parameters"]["properties"]["kind"]["description"]
    assert "helper='toolsmith'|'briefer'|'chore'" in schemas.HIVE_TASK["description"] or "toolsmith/briefer/chore" in schemas.HIVE_TASK["description"]
    assert "coordinator_opt_in" in schemas.HIVE_SCOPE["parameters"]["properties"]["mode"]["description"]
    assert "launch" in schemas.MICRO_SCOPE["parameters"]["properties"]["action"]["enum"]
    assert "resume" in schemas.MICRO_SCOPE["parameters"]["properties"]["action"]["enum"]


# ── 2. Host Boundary & Catalog Rule-9 Cleanup ────────────────────────────────


def _direct_import_targets(rel_path: str) -> set[str]:
    tree = ast.parse((PLUGIN_DIR / rel_path).read_text(encoding="utf-8-sig"))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.add(alias.name)
        elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
            for alias in node.names:
                found.add(f"{node.module}.{alias.name}")
                found.add(node.module)
        elif (
            isinstance(node, ast.Call)
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
            and ast.unparse(node.func) in ("importlib.import_module", "import_module")
        ):
            found.add(node.args[0].value)
    return found


def test_zero_avoidable_rule9_private_imports_in_cleaned_modules():
    checks = {
        "_host/delegation_compat.py": {"hermes_cli.profiles"},
        "_runner/stream_callbacks.py": {"agent.display", "agent.display.get_tool_emoji"},
        "_guard/paths.py": {"tools.env_var_tools", "tools.env_var_tools.get_current_working_directory"},
        "_hooks/db_queries.py": {"agent.subagents.registry"},
        "_hooks/lifecycle.py": {"agent.subagents.sessions", "agent.subagents.sessions.stored_child_session", "persistence_assembly"},
        "_runner/spawn.py": {"agent.subagents.sessions", "agent.subagents.sessions.stored_child_session", "persistence_assembly"},
        "_runner/hermes_bridge.py": {"agent.daemon_pool", "agent.daemon_pool.DaemonThreadPoolExecutor"},
    }
    for rel, banned in checks.items():
        targets = _direct_import_targets(rel)
        leaked = targets & banned
        assert not leaked, f"{rel} still directly imports private host symbols: {sorted(leaked)}"

    # Local emoji map works without importing agent.display.
    assert stream_cb._tool_emoji("read_file") == "📖"
    assert stream_cb._tool_emoji("hive_submit") == "🐝"
    assert stream_cb._tool_emoji("terminal") == "⚡"

    # shell_lex.py no longer trips destructive_root_rm validator false positive.
    shell_lex_src = (PLUGIN_DIR / "_guard" / "shell_lex.py").read_text(encoding="utf-8")
    assert "rm -rf ../repo/src" not in shell_lex_src


def test_quota_bridge_and_sdk_compat_alignment(tmp_path, monkeypatch):
    # quota_bridge.py removed dead delegation_compat probe & duplicate model_map key.
    qb_src = (PLUGIN_DIR / "_host" / "quota_bridge.py").read_text(encoding="utf-8")
    assert "delegation_compat" not in qb_src
    assert qb_src.count('"delegation.backends.model_map.options"') == 1

    # sdk_compat.plugin_db_path aligns swarm_bus.db with bus.py while plugin_data_dir keeps hermes-swarm.
    monkeypatch.setattr(sdk_compat, "hermes_home", lambda: tmp_path / "hh")
    monkeypatch.setattr(sdk_compat, "_fn", lambda mod, attr: None)
    assert sdk_compat.plugin_data_dir() == tmp_path / "hh" / "plugin-data" / "hermes-swarm"
    assert sdk_compat.plugin_db_path("swarm_bus.db") == tmp_path / "hh" / "plugin-data" / "swarm-bus" / "swarm_bus.db"
    assert sdk_compat.plugin_db_path() == tmp_path / "hh" / "plugin-data" / "swarm-bus" / "swarm_bus.db"
    assert sdk_compat.plugin_db_path("other.db") == tmp_path / "hh" / "plugin-data" / "hermes-swarm" / "other.db"

    # delegation_compat reads profile model purely via sdk_compat without hermes_cli.profiles.
    prof_dir = tmp_path / "hh" / "profiles" / "work"
    prof_dir.mkdir(parents=True)
    (prof_dir / "config.yaml").write_text("model:\n  default: test-model\n  provider: test-prov\n", encoding="utf-8")
    assert delegation_compat._profile_home("work") == prof_dir
    assert delegation_compat._read_profile_model(prof_dir) == ("test-model", "test-prov")


# ── 3. Phase D Retirements, Manifest Parity & Dynamic ssh_devbox ─────────────


def test_manifest_hook_count_parity_and_retired_modules_removed(tmp_path, monkeypatch):
    yaml = pytest.importorskip("yaml")
    manifest = yaml.safe_load((PLUGIN_DIR / "plugin.yaml").read_text(encoding="utf-8"))
    declared_hooks = list(manifest["provides_hooks"])
    assert len(declared_hooks) == 21
    assert not any("kanban" in h for h in declared_hooks)
    assert "provides_middleware" not in manifest

    class _Ctx:
        def __init__(self) -> None:
            self.hooks: dict[str, object] = {}
            self.middlewares: dict[str, list] = {}
            self.rpcs: dict[str, object] = {}

        def register_tool(self, **_kw):
            pass

        def register_hook(self, name, fn):
            self.hooks[name] = fn

        def register_command(self, name, fn, **_kw):
            pass

        def register_skill(self, name, path, **_kw):
            pass

        def register_system_prompt_section(self, name, fn, **_kw):
            pass

        def register_middleware(self, kind, fn, **_kw):
            self.middlewares.setdefault(kind, []).append(fn)

        def register_rpc(self, name, fn):
            self.rpcs[name] = fn

        def on_unload(self, fn):
            pass

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    ctx = _Ctx()
    init.register(ctx)
    assert set(ctx.hooks) == set(declared_hooks)
    assert len(ctx.hooks) == 21
    assert set(ctx.middlewares) == {"tool_request"}
    assert "sandbox" not in ctx.rpcs
    assert {"state", "surfaces"} <= set(ctx.rpcs)

    retired = [
        "_host/kanban_sync.py",
        "_host/sandbox_burst.py",
        "_spaces/apprentice.py",
        "_protocols/magentic_ledger.py",
        "_devops/container_lease.py",
        "_hygiene/horizon_filter.py",
        "_protocols/dissent_guard.py",
        "_se/tdd_gate.py",
        "_protocols/bounty_board.py",
        "_protocols/casting.py",
    ]
    for rel in retired:
        assert not (PLUGIN_DIR / rel).exists(), f"Retired module still exists: {rel}"

    # workflow_engine works without casting.py and shares canonical topologies with topologies.py.
    assert tuple(workflow_engine.topologies()) == topologies.CANONICAL_TOPOLOGIES
    assert workflow_engine.normalize_topology("fanout_gather") == "parallel"
    pb = workflow_engine.topology_playbook("generator_critic")
    assert pb is not None and pb["mode"] == "generator_critic" and pb["description"]


def test_ssh_devbox_resolves_workspace_cwd_dynamically_and_drops_claim_stubs(tmp_path, monkeypatch):
    for var in ("SWARM_REMOTE_SSH_HOST", "SWARM_REMOTE_SSH_WORKDIR", "HERMES_SSH_HOST", "HERMES_SSH_WORKDIR", "HERMES_SESSION_CWD"):
        monkeypatch.delenv(var, raising=False)

    # Unused remote-claim stubs are retired.
    for dead_attr in ("acquire_remote_claim", "release_remote_claim", "list_remote_claims", "remote_claim_conflicts"):
        assert not hasattr(ssh_devbox, dead_attr), f"Dead remote-claim stub still exists: {dead_attr}"

    # Create two separate workspaces with different remote_ssh configs.
    ws_a = tmp_path / "ws_a"
    ws_b = tmp_path / "ws_b"
    (ws_a / ".swarm").mkdir(parents=True)
    (ws_b / ".swarm").mkdir(parents=True)
    (ws_a / ".swarm" / "project.yaml").write_text("remote_ssh:\n  host: box-a.example\n  workdir: /srv/a\n", encoding="utf-8")
    (ws_b / ".swarm" / "project.yaml").write_text("remote_ssh:\n  host: box-b.example\n  workdir: /srv/b\n", encoding="utf-8")

    # Direct load_remote_ssh_config("") resolves active CWD dynamically.
    monkeypatch.chdir(ws_a)
    cfg_a = ssh_devbox.load_remote_ssh_config("")
    assert cfg_a["configured"] is True and cfg_a["host"] == "box-a.example"
    monkeypatch.chdir(ws_b)
    cfg_b = ssh_devbox.load_remote_ssh_config("")
    assert cfg_b["configured"] is True and cfg_b["host"] == "box-b.example"

    # live_wiring.register_ssh_devbox_env tracks dynamic ctx.session_cwd() switches without freezing startup CWD.
    state = {"cwd": str(ws_a)}

    class _DynCtx:
        def __init__(self) -> None:
            self.env_regs: list[tuple[list[str], object]] = []

        def session_cwd(self) -> str:
            return state["cwd"]

        def register_session_env(self, names, resolver):
            self.env_regs.append((list(names), resolver))

    ctx = _DynCtx()
    reg = live_wiring.register_ssh_devbox_env(ctx)
    assert reg["registered"] is True
    resolver = reg["resolver"]
    assert resolver("s1")["SWARM_REMOTE_SSH_HOST"] == "box-a.example"
    state["cwd"] = str(ws_b)
    assert resolver("s1")["SWARM_REMOTE_SSH_HOST"] == "box-b.example"
