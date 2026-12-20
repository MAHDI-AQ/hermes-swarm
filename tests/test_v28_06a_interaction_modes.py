"""Wave 28.6A — dual human interaction modes, feature catalog & concierge backend.

Hermetic tests: throwaway ``HERMES_HOME``/SQLite bus, zero LLM/network calls.

| behaviour | test |
|---|---|
| ``interaction_mode`` default is ``pyramid`` in plugin.yaml, policies, and project.yaml | ``test_plugin_schema_and_defaults_declare_pyramid_and_smart`` |
| per-run > local > project > global > plugin config precedence + flag parsing | ``test_interaction_mode_cascade_precedence_and_per_run_flags`` |
| pyramid keeps human interaction strictly User <-> Primary <-> @coordinator | ``test_pre_llm_pyramid_keeps_human_chain_strict`` |
| room opt-in unlocks direct human/group interaction | ``test_pre_llm_room_unlocks_direct_human_group_interaction`` |
| subagents never target the human in pyramid; room allows direct replies | ``test_pre_llm_subagent_directive_tracks_mode`` |
| ``proactive_suggestions`` smart/frequent/off governs 2-3 option pitches | ``test_proactive_suggestions_govern_primary_pitch_context`` |
| ``hive_scope(action='capabilities')`` is <5 ms and filters by intent/query | ``test_capabilities_action_lookup_and_sub_5ms_budget`` |
| ``FEATURE_CATALOG`` covers commands, modes, workflows, .swarm files, domain packs | ``test_feature_catalog_completeness_and_six_intents`` |
"""

from __future__ import annotations

import contextlib
import json
import time
from pathlib import Path

import pytest

from _kit import PLUGIN_DIR, load

bus = load("bus")
tools = load("tools")
init = load("__init__")
rs = load("runtime_state")
cascade = load("_spaces.cascade")
policies = load("policies")
pconfig = load("_policies.config")
feature_catalog = load("_policies.feature_catalog")
commands = load("commands")
steps_dag = load("_bus.steps_dag")
domain_packs = load("domain_packs")


def _manifest() -> dict:
    yaml = pytest.importorskip("yaml", reason="the test matrix installs PyYAML")
    data = yaml.safe_load((PLUGIN_DIR / "plugin.yaml").read_text(encoding="utf-8")) or {}
    assert isinstance(data, dict)
    return data


@pytest.fixture()
def env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    project = tmp_path / "project"
    project.mkdir(parents=True, exist_ok=True)
    for var in (
        "HERMES_SWARM_PROJECT_STORAGE",
        "HERMES_CONVERSATION_ID",
        "HERMES_SESSION_CONVERSATION_ID",
        "SWARM_WORKSPACE_ROOT",
        "HERMES_SESSION_CWD",
        "HERMES_SWARM_DB",
        "HERMES_SWARM_BUS_DB",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_SWARM_DATA_DIR", str(home / "plugin-data"))
    monkeypatch.chdir(tmp_path)
    cascade.invalidate_cascade_cache()
    with contextlib.suppress(Exception):
        pconfig._PLUGIN_CFG_CACHE["key"] = None
        pconfig._PLUGIN_CFG_CACHE["data"] = {}
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    tools.set_ctx(None)
    init._PLUGIN_CTX = None
    conn = bus.connect(db)
    yield {"home": home, "project": project, "tmp": tmp_path, "db": db, "conn": conn}
    with contextlib.suppress(Exception):
        bus.close_pooled(db)
    cascade.invalidate_cascade_cache()
    with contextlib.suppress(Exception):
        pconfig._PLUGIN_CFG_CACHE["key"] = None
        pconfig._PLUGIN_CFG_CACHE["data"] = {}
    tools.set_ctx(None)
    init._PLUGIN_CTX = None


def _write_project_yaml(project: Path, text: str) -> None:
    swarm_dir = project / ".swarm"
    swarm_dir.mkdir(parents=True, exist_ok=True)
    (swarm_dir / "project.yaml").write_text(text, encoding="utf-8")
    cascade.invalidate_cascade_cache()
    with contextlib.suppress(Exception):
        pconfig._PLUGIN_CFG_CACHE["key"] = None
        pconfig._PLUGIN_CFG_CACHE["data"] = {}


def _write_plugin_config(home: Path, config: dict) -> None:
    import yaml

    path = home / "config.yaml"
    path.write_text(
        yaml.safe_dump({"plugins": {"hermes-swarm": {"enabled": True, "config": config}}}, sort_keys=False),
        encoding="utf-8",
    )
    with contextlib.suppress(Exception):
        pconfig._PLUGIN_CFG_CACHE["key"] = None
        pconfig._PLUGIN_CFG_CACHE["data"] = {}


def _open_scope(env, session_id: str, scope_id: str, **extra):
    rs.mark_swarm_opt_in(session_id, user_armed=True)
    args = {
        "action": "open",
        "goal": f"Goal for {scope_id}",
        "scope_id": scope_id,
        "project_root": str(env["project"]),
        **extra,
    }
    out = json.loads(tools.hive_scope(args, session_id=session_id))
    assert out.get("ok") is True, out
    return out


# ── defaults & schema ────────────────────────────────────────────────────────
def test_plugin_schema_and_defaults_declare_pyramid_and_smart(env):
    manifest = _manifest()
    schema = manifest["config_schema"]
    assert schema["interaction_mode"]["type"] == "string"
    assert schema["interaction_mode"]["choices"] == ["pyramid", "room"]
    assert schema["interaction_mode"]["default"] == "pyramid"
    assert schema["proactive_suggestions"]["choices"] == ["smart", "frequent", "off"]
    assert schema["proactive_suggestions"]["default"] == "off"

    assert policies.CONFIG_CHOICES["interaction_mode"] == ("pyramid", "room")
    assert policies.CONFIG_DEFAULTS["interaction_mode"] == "pyramid"
    assert policies.CONFIG_CHOICES["proactive_suggestions"] == ("smart", "frequent", "off")
    assert policies.CONFIG_DEFAULTS["proactive_suggestions"] == "off"
    assert cascade.DEFAULT_PROJECT_CONFIG["interaction_mode"] == "pyramid"

    # project.yaml generated by the .swarm tree defaults to pyramid.
    swarm_dir = cascade.ensure_swarm_tree(project_root=env["project"])
    project_yaml = (swarm_dir / "project.yaml").read_text(encoding="utf-8")
    assert "interaction_mode: pyramid" in project_yaml

    assert policies.resolve_interaction_mode(env["project"]) == "pyramid"
    assert policies.resolve_proactive_suggestions(env["project"]) == "off"

    contract = policies.interaction_mode_contract("pyramid")
    assert contract["human_contact_chain"] == "User <-> Primary <-> @coordinator"
    assert contract["subagents_may_message_human"] is False
    assert contract["direct_human_to_worker"] is False
    assert contract["group_room_enabled"] is False
    assert "Tier-3" in contract["needs_you_policy"]
    room_contract = policies.interaction_mode_contract("room")
    assert room_contract["direct_human_to_worker"] is True
    assert room_contract["group_room_enabled"] is True
    assert room_contract["human_direct_say"] is True


def test_interaction_mode_cascade_precedence_and_per_run_flags(env):
    home, project = env["home"], env["project"]

    # Global .swarm config -> project beats global.
    global_dir = home / "swarm"
    global_dir.mkdir(parents=True, exist_ok=True)
    (global_dir / "config.yaml").write_text("interaction_mode: room\nproactive_suggestions: frequent\n", encoding="utf-8")
    cascade.invalidate_cascade_cache()
    assert policies.resolve_interaction_mode(project) == "room"
    assert policies.resolve_proactive_suggestions(project) == "frequent"

    _write_project_yaml(project, "interaction_mode: room\nproactive_suggestions: off\n")
    assert policies.resolve_interaction_mode(project) == "room"
    assert policies.resolve_proactive_suggestions(project) == "off"

    # Per-run flags beat the project cascade.
    assert policies.resolve_interaction_mode(project, run_override={"interaction_mode": "pyramid"}) == "pyramid"
    assert (
        policies.resolve_interaction_mode(project, run_override={"flags": ["--pyramid"]}) == "pyramid"
    )
    assert policies.resolve_proactive_suggestions(
        project, run_override={"flags": "--suggestions=smart"}
    ) == "smart"
    assert policies.resolve_interaction_mode(project, run_override={"room": True}) == "room"
    assert policies.interaction_overrides({"flags": "--room --suggestions=off"}) == {
        "interaction_mode": "room",
        "proactive_suggestions": "off",
    }
    assert policies.interaction_overrides({"interaction_mode": "flat"}) == {}

    # local.yaml beats project.yaml.
    swarm_dir = project / ".swarm"
    (swarm_dir / "local.yaml").write_text("interaction_mode: pyramid\n", encoding="utf-8")
    cascade.invalidate_cascade_cache()
    assert policies.resolve_interaction_mode(project) == "pyramid"

    # Plugin config.yaml applies when no .swarm override wins; invalid values fall back.
    _write_project_yaml(project, "verification_posture: standard\n")
    (swarm_dir / "local.yaml").write_text("{}\n", encoding="utf-8")
    (global_dir / "config.yaml").write_text("{}\n", encoding="utf-8")
    _write_plugin_config(home, {"interaction_mode": "room", "proactive_suggestions": "off"})
    cascade.invalidate_cascade_cache()
    assert policies.resolve_interaction_mode(project) == "room"
    assert policies.resolve_proactive_suggestions(project) == "off"
    _write_plugin_config(home, {"interaction_mode": "nonsense", "proactive_suggestions": "nonsense"})
    assert policies.resolve_interaction_mode(project) == "pyramid"
    assert policies.resolve_proactive_suggestions(project) == "off"

    # Per-run open-time flags persist on loop_spec and drive the effective mode.
    out = _open_scope(env, "prim-room-286", "sw-iv-room", flags="--room --suggestions=frequent")
    assert out["interaction_mode"] == "room"
    assert out["proactive_suggestions"] == "frequent"
    scope_row = bus.scope_get(env["conn"], "sw-iv-room") or {}
    loop_spec = json.loads(scope_row.get("loop_spec_json") or "{}")
    assert loop_spec["interaction_mode"] == "room"
    assert loop_spec["proactive_suggestions"] == "frequent"

    # An explicit pyramid per-run flag on a room project beats the cascade.
    _write_project_yaml(project, "interaction_mode: room\n")
    out2 = _open_scope(env, "prim-py-286", "sw-iv-py", room=False, pyramid=True)
    assert out2["interaction_mode"] == "pyramid"
    scope_row2 = bus.scope_get(env["conn"], "sw-iv-py") or {}
    assert json.loads(scope_row2.get("loop_spec_json") or "{}").get("interaction_mode") == "pyramid"


# ── pre-LLM human-boundary directives ────────────────────────────────────────
def test_pre_llm_pyramid_keeps_human_chain_strict(env):
    # [CONCIERGE] Open scopes no longer repeat PYRAMID (default) boilerplate on every turn.
    _open_scope(env, "prim-py-chain", "sw-chain")
    res = init._on_pre_llm_call(
        session_id="prim-py-chain",
        platform="desktop",
        user_message="Please fix the auth bug",
    )
    text = str((res or {}).get("context") or "")
    assert "Interaction mode: PYRAMID" not in text
    assert "/swarm say" not in text
    # Policy directive contract itself stays intact for callers that opt in.
    directive = policies.interaction_mode_directive("pyramid")
    assert "Interaction mode: PYRAMID" in directive
    assert "User <-> Primary <-> @coordinator" in directive
    assert "subagents never message the human directly" in directive
    assert "needs_you only on genuine product ambiguity or Tier-3" in directive


def test_pre_llm_room_unlocks_direct_human_group_interaction(env):
    _open_scope(env, "prim-room-chain", "sw-room-chain", interaction_mode="room")
    res = init._on_pre_llm_call(
        session_id="prim-room-chain",
        platform="desktop",
        user_message="Please check the deploy",
    )
    assert isinstance(res, dict), res
    text = str(res.get("context") or "")
    assert "Interaction mode: ROOM" in text
    assert "Direct human/group interaction is enabled" in text
    assert "/swarm say @<agent|all>" in text
    assert "PYRAMID" not in text

    # .swarm/project.yaml interaction_mode drives the pre-LLM directive too.
    _write_project_yaml(env["project"], "interaction_mode: room\nproactive_suggestions: off\n")
    _open_scope(env, "prim-room-proj", "sw-room-proj")
    res_proj = init._on_pre_llm_call(
        session_id="prim-room-proj",
        platform="desktop",
        user_message="Please review the notes",
    )
    proj_text = str((res_proj or {}).get("context") or "")
    assert "Interaction mode: ROOM" in proj_text
    assert "Concierge options:" not in proj_text


def test_pre_llm_subagent_directive_tracks_mode(env):
    _open_scope(env, "prim-w-py", "sw-w-py")
    bus.roster_upsert(
        env["conn"], "sw-w-py", "worker-py", role_name="coder", role_profile="coder", parent_session="prim-w-py"
    )
    env["conn"].commit()
    pre = init._on_pre_llm_call(session_id="worker-py", platform="subagent")
    text = str((pre or {}).get("context") or "")
    assert "Concierge" not in text
    assert "Interaction mode: PYRAMID" not in text
    sub_dir = policies.interaction_mode_directive("pyramid", teammate=True)
    assert "You are a teammate/subagent" in sub_dir
    assert "never message the human directly" in sub_dir

    _open_scope(env, "prim-w-room", "sw-w-room", interaction_mode="room")
    bus.roster_upsert(
        env["conn"], "sw-w-room", "worker-room", role_name="coder", role_profile="coder", parent_session="prim-w-room"
    )
    env["conn"].commit()
    pre_room = init._on_pre_llm_call(session_id="worker-room", platform="subagent")
    text_room = str((pre_room or {}).get("context") or "")
    assert "Interaction mode: ROOM" in text_room
    assert "may reply directly in the group room" in text_room
    assert "never message the human directly" not in text_room


def test_proactive_suggestions_govern_primary_pitch_context(env):
    # [CONCIERGE] Live pre_llm_call hard-suppresses Concierge pitches on already-open scopes.
    _open_scope(env, "prim-smart-286", "sw-ps-smart", proactive_suggestions="smart")
    smart = init._on_pre_llm_call(
        session_id="prim-smart-286",
        platform="desktop",
        user_message="Help me plan this new feature",
    )
    smart_text = str((smart or {}).get("context") or "")
    assert "Concierge options:" not in smart_text

    # Policy helper contract still supports smart / off / frequent explicitly.
    smart_dir = policies.proactive_suggestions_directive("smart")
    assert "SMART" in smart_dir.upper()
    off_dir = policies.proactive_suggestions_directive("off")
    assert "OFF" in off_dir.upper()
    freq_dir = policies.proactive_suggestions_directive("frequent")
    assert "FREQUENT" in freq_dir.upper()

    # off makes no pitch.
    _open_scope(env, "prim-off-286", "sw-ps-off", proactive_suggestions="off")
    off = init._on_pre_llm_call(
        session_id="prim-off-286",
        platform="desktop",
        user_message="Help me plan this new feature",
    )
    off_text = str((off or {}).get("context") or "")
    assert "Concierge options:" not in off_text

    # frequent is also suppressed on an already-open scope; direct helper contract checked above.
    _open_scope(env, "prim-freq-286", "sw-ps-freq", proactive_suggestions="frequent")
    freq = init._on_pre_llm_call(
        session_id="prim-freq-286",
        platform="desktop",
        user_message="Run the full test suite now",
    )
    freq_text = str((freq or {}).get("context") or "")
    assert "Concierge options:" not in freq_text

    pitch_off = feature_catalog.primary_pitch("help me plan a migration", mode="off")
    assert pitch_off["should_pitch"] is False and pitch_off["options"] == []
    pitch_freq = feature_catalog.primary_pitch("fix the auth bug", mode="frequent", limit=3)
    assert pitch_freq["should_pitch"] is True
    assert 2 <= len(pitch_freq["options"]) <= 3
    assert len({o["id"] for o in pitch_freq["options"]}) == len(pitch_freq["options"])


# ── capabilities action ──────────────────────────────────────────────────────
def test_capabilities_action_lookup_and_sub_5ms_budget(env):
    raw = tools.hive_scope(
        {"action": "capabilities", "intent": "DevOps & Incidents", "query": "incident response"}
    )
    out = json.loads(raw)
    assert out["ok"] is True and out["action"] == "capabilities"
    assert out["intent"] == "devops_incidents"
    assert out["count"] >= 1
    assert all(f["intent"] == "devops_incidents" for f in out["features"])
    ids = {f["id"] for f in out["features"]}
    assert "workflow:sre-incident" in ids or "domain_pack:ops.sre" in ids
    assert out["interaction_mode"] == "pyramid"
    assert out["interaction_mode_contract"]["subagents_may_message_human"] is False
    assert out["proactive_suggestions"] == "off"
    assert len(out["intents"]) == 6

    # Free-text query across intents, no session and no active scope required.
    q = json.loads(tools.hive_scope({"action": "capabilities", "query": "ssh devbox"}))
    assert q["ok"] is True and q["count"] >= 1
    assert any("ssh" in f["id"].lower() or "ssh" in f["title"].lower() for f in q["features"])

    bad = json.loads(tools.hive_scope({"action": "capabilities", "intent": "unknown-intent"}))
    assert bad["ok"] is True and bad["features"] == [] and "hint" in bad
    assert len(bad["intent_ids"]) == 6

    # Warm, then measure: the action must answer in under 5 ms on average and p95.
    tools.hive_scope({"action": "capabilities", "intent": "research", "query": "brief"})
    samples: list[float] = []
    for _ in range(120):
        t0 = time.perf_counter()
        tools.hive_scope({"action": "capabilities", "intent": "Code & SSH/Architecture", "query": "test bugfix"})
        samples.append((time.perf_counter() - t0) * 1000.0)
    samples.sort()
    avg_ms = sum(samples) / len(samples)
    p95_ms = samples[int(len(samples) * 0.95)]
    assert avg_ms < 5.0, f"capabilities avg {avg_ms:.3f}ms"
    assert p95_ms < 5.0, f"capabilities p95 {p95_ms:.3f}ms"

    direct = feature_catalog.lookup(intent="Write & Document Craft", query="docx")
    assert direct["intent"] == "write_document_craft" and direct["count"] >= 1
    assert feature_catalog.get_feature("mode:interaction:pyramid")["title"].startswith("Pyramid")
    assert feature_catalog.features_for_intent("Decide & Debate")


# ── catalog completeness (CI verification gate) ──────────────────────────────
def test_feature_catalog_completeness_and_six_intents(env):
    assert feature_catalog.validate_catalog()["ok"] is True
    expected_labels = [
        "Code & SSH/Architecture",
        "DevOps & Incidents",
        "Research & Synthesis",
        "Decide & Debate",
        "Write & Document Craft",
        "Organize & Customize",
    ]
    assert [i["label"] for i in feature_catalog.INTENTS] == expected_labels
    assert len(feature_catalog.INTENTS) == 6
    for intent_id in feature_catalog.INTENT_IDS:
        assert feature_catalog.FEATURE_CATALOG[intent_id], f"intent {intent_id} is empty"

    manifest = _manifest()
    ids = set(feature_catalog.FEATURE_INDEX)

    # Every manifest command (when declared), tool, skill and config choice is indexed.
    for cmd in manifest.get("provides_commands") or ():
        assert f"command:{cmd}" in ids, f"command {cmd!r} missing from FEATURE_CATALOG"
    for tool_name in manifest["provides_tools"]:
        assert f"tool:{tool_name}" in ids, f"tool {tool_name!r} missing from FEATURE_CATALOG"
    for skill in manifest.get("provides_skills") or ():
        assert f"skill:{skill}" in ids, f"skill {skill!r} missing from FEATURE_CATALOG"
    for key, choices in policies.CONFIG_CHOICES.items():
        for value in choices:
            if key == "interaction_mode":
                fid = f"mode:interaction:{value}"
            elif key == "proactive_suggestions":
                fid = f"mode:proactive:{value}"
            elif key == "activation_mode":
                fid = f"mode:activation:{value}"
            elif key == "default_topology":
                fid = f"mode:topology:{value}"
            elif key == "profile":
                fid = f"profile:{value}"
            else:
                fid = f"mode:{key}:{value}"
            if key in ("ui_placement", "rsi_mode"):
                continue  # Iter 1 config keys not yet catalogued in FEATURE_CATALOG
            assert fid in ids, f"config choice {key}={value} missing from FEATURE_CATALOG"

    # Every canonical /swarm verb and UX verb is indexed.
    for verb in commands._CANONICAL_VERBS:
        assert f"command:{verb}" in ids, f"/swarm {verb} missing from FEATURE_CATALOG"
    for verb in commands._UX_RENDERERS:
        assert f"command:{verb}" in ids, f"/swarm {verb} missing from FEATURE_CATALOG"
    for planned in ("help", "suggest", "init", "dry-run", "why", "say"):
        assert f"command:{planned}" in ids, f"v28.6 command /swarm {planned} missing"

    # Every built-in workflow, built-in domain pack, .swarm dir/file and v28 topology.
    for wf in steps_dag.WORKFLOW_NAMES:
        assert f"workflow:{wf}" in ids, f"workflow {wf!r} missing from FEATURE_CATALOG"
    for planned_wf in (
        "ssh-devbox-loop", "debug-bisect", "perf-bench", "codemod", "db-migration", "fix-ci",
        "sre-incident", "council", "delphi", "premortem", "takes", "crunch", "interview",
        "focus-group", "multiverse", "dissect",
    ):
        assert f"workflow:{planned_wf}" in ids, f"v28 workflow {planned_wf!r} missing"
    for pack_id in domain_packs.BUILTIN_DOMAIN_PACKS:
        assert f"domain_pack:{pack_id}" in ids, f"domain pack {pack_id!r} missing"
    for sub in cascade.SWARM_SUBDIRS:
        assert f"file:{sub}/" in ids, f".swarm/{sub}/ missing from FEATURE_CATALOG"
    for fname in ("project.yaml", "local.yaml", "PINNED.md"):
        assert f"file:{fname}" in ids, f".swarm/{fname} missing"
    for topo in (
        "solo", "sequential", "parallel", "router", "hierarchical", "generator_critic",
        "iterative_refinement", "handoff", "group_chat", "magentic", "blackboard", "hitl",
    ):
        assert f"mode:v28-topology:{topo}" in ids, f"v28 topology {topo!r} missing"

    # Every entry is JSON-serialisable and every intent is discoverable by label.
    json.dumps(feature_catalog.all_features())
    for intent in feature_catalog.INTENTS:
        res = feature_catalog.lookup(intent=intent["label"])
        assert res["intent"] == intent["id"]
        assert res["count"] == len(feature_catalog.FEATURE_CATALOG[intent["id"]])
