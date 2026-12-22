"""v0.36.5 Lane A failing-first regressions — truthful schemas, MICRO parity & honest launch receipt."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from _kit import load

bus = load("bus")
schemas = load("schemas")
tools = load("tools")


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    hh = tmp_path / "hermes-home"
    hh.mkdir()
    proj = tmp_path / "project"
    proj.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(hh))
    monkeypatch.setenv("HERMES_SWARM_DATA_DIR", str(hh / "plugin-data"))
    monkeypatch.setenv("HERMES_SWARM_REQUIRE_OPT_IN", "0")
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: str(db))
    tools.set_ctx(None)
    conn = bus.connect(db, pooled=False)
    yield {"conn": conn, "db": db, "hh": hh, "proj": proj, "tmp": tmp_path}
    tools.set_ctx(None)
    try:
        conn.close()
    except Exception:
        pass
    try:
        bus.close_pooled(db)
    except Exception:
        pass


# ── 1. Hard schema budgets ───────────────────────────────────────────────────


def test_schemas_hard_budgets() -> None:
    assert len(schemas.ALL_SCHEMAS) == 9
    compact = json.dumps(schemas.ALL_SCHEMAS, separators=(",", ":"))
    default = json.dumps(schemas.ALL_SCHEMAS)
    assert len(compact) <= 14_000, f"compact ALL_SCHEMAS={len(compact)} > 14000"
    assert len(default) <= 14_000, f"default ALL_SCHEMAS={len(default)} > 14000"
    assert schemas.MICRO_SCHEMA_MAX_TOKENS <= 800
    for seat, names in schemas.SEAT_MICRO_SCHEMAS.items():
        toks = schemas.estimate_schema_tokens([schemas.MICRO_SCHEMAS[n] for n in names])
        assert toks <= schemas.MICRO_SCHEMA_MAX_TOKENS, f"{seat}={toks} > {schemas.MICRO_SCHEMA_MAX_TOKENS}"
    for mgr in ("coordinator", "lead"):
        toks = schemas.estimate_schema_tokens([schemas.MICRO_SCHEMAS[n] for n in schemas.SEAT_MICRO_SCHEMAS[mgr]])
        assert toks <= 775, f"{mgr}={toks} > 775"


# ── 2. HIVE_SCOPE phantom params, steps[].read_only, op & target docs ────────


def test_hive_scope_declares_active_props_and_op_target_docs() -> None:
    props = schemas.HIVE_SCOPE["parameters"]["properties"]
    expected_types = {
        "needs_coordinator": "boolean",
        "topology": "string",
        "cwd": "string",
        "reason": "string",
        "targets": "array",
        "force": "boolean",
        "requeue_steps": "boolean",
        "parent_scope_id": "string",
        "parent_step_id": "integer",
    }
    for name, typ in expected_types.items():
        assert name in props, f"HIVE_SCOPE missing {name}"
        assert props[name].get("type") == typ, (name, props[name])

    step_props = props["steps"]["items"]["properties"]
    assert step_props.get("read_only", {}).get("type") == "boolean"

    op_desc = str(props["op"].get("description") or "").lower()
    for tok in ("step_control", "member_control", "config", "skip", "reset_attempts", "retire", "nudge", "reset"):
        assert tok in op_desc, f"HIVE_SCOPE.op description missing {tok!r}: {op_desc}"

    target_desc = str(props["target"].get("description") or "")
    assert "all_settled" in target_desc and "retire" in target_desc.lower(), target_desc


# ── 3. HIVE_SUBMIT truthful description & property semantics ─────────────────


def test_hive_submit_description_and_semantics_match_real_properties() -> None:
    desc = schemas.HIVE_SUBMIT["description"]
    desc_low = desc.lower()
    for phantom in ("files_changed", "evidence_refs", "metadata"):
        assert phantom not in desc_low, f"phantom {phantom!r} still in HIVE_SUBMIT.description: {desc}"
    for real in ("files", "evidence", "partial", "blocker"):
        assert real in desc_low, f"real prop {real!r} missing from HIVE_SUBMIT.description: {desc}"

    sp = schemas.HIVE_SUBMIT["parameters"]["properties"]
    assert sp["resolved_falsifiers"].get("description")
    ev_desc = str(sp["evidence"].get("description") or "").lower()
    assert "cmd" in ev_desc or "path" in ev_desc, ev_desc
    assert "ok" in ev_desc, ev_desc
    cl_desc = str(sp["claims"].get("description") or "").lower()
    assert "text" in cl_desc and "source" in cl_desc, cl_desc
    assert sp["checklist_completed"].get("description")
    art_desc = str(sp["artifacts"].get("description") or "").lower()
    assert "name" in art_desc and "kind" in art_desc and "path" in art_desc, art_desc
    vd_desc = str(sp["verdict_data"].get("description") or "").lower()
    assert "advisories" in vd_desc and "non-blocking" in vd_desc, vd_desc


# ── 4. HIVE_REVIEW, HIVE_POST, HIVE_SPAWN truthful contracts ─────────────────


def test_hive_review_post_spawn_truthful_contracts() -> None:
    rp = schemas.HIVE_REVIEW["parameters"]["properties"]
    for field in ("falsifier", "tool_output", "verified_tool_output", "new_evidence", "evidence_ref"):
        assert field in rp, f"HIVE_REVIEW missing {field}"
        assert rp[field].get("type") == "string", (field, rp[field])

    gp_desc = str(schemas.HIVE_POST["parameters"]["properties"]["grant_paths"].get("description") or "").lower()
    assert "widen" in gp_desc and "steer" in gp_desc and "decision" in gp_desc and "resolves" in gp_desc, gp_desc

    iso_desc = str(schemas.HIVE_SPAWN["parameters"]["properties"]["isolation"].get("description") or "").lower()
    assert "auto=worktree" in iso_desc and "shared_claims" in iso_desc, iso_desc

    spawn_desc = schemas.HIVE_SPAWN["description"].lower()
    for role in ("verifier", "auditor", "breaker", "critic", "security"):
        assert role in spawn_desc, f"HIVE_SPAWN.description missing judge role {role!r}"
    assert "review_paths" in spawn_desc


# ── 5. MICRO_SCHEMAS parity for small local models (Qwen4 35B) ───────────────


def test_micro_schemas_qwen4_parity() -> None:
    m_scope = schemas.MICRO_SCOPE["parameters"]["properties"]
    assert m_scope.get("needs_coordinator", {}).get("type") == "boolean"
    assert m_scope.get("topology", {}).get("type") == "string"

    m_spawn = schemas.MICRO_SPAWN["parameters"]["properties"]
    assert m_spawn.get("depends_on", {}).get("type") == "array"
    assert m_spawn.get("review_paths", {}).get("type") == "array"

    m_submit = schemas.MICRO_SUBMIT["parameters"]["properties"]
    assert m_submit.get("verdict_data", {}).get("type") == "object"


# ── 6. Honest deferred launch receipt & slim echo ────────────────────────────


def test_launch_deferred_to_coordinator_has_empty_lanes_and_slim_receipt(env, monkeypatch: pytest.MonkeyPatch) -> None:
    orig_spawn = tools.hive_spawn
    monkeypatch.setattr(
        tools,
        "hive_spawn",
        lambda sub_args, **_kw: json.dumps(
            {
                "ok": True,
                "launched": True,
                "step_id": 1,
                "name": sub_args.get("name", "coordinator"),
                "role": sub_args.get("role", "coordinator"),
            }
        ),
    )
    try:
        res = json.loads(
            tools.hive_scope(
                {
                    "action": "launch",
                    "goal": "Build analytics dashboard",
                    "cwd": str(env["proj"]),
                    "needs_coordinator": True,
                    "coordinator_opt_in": True,
                    "wait": False,
                },
                session_id="owner-365a-def",
            )
        )
    finally:
        monkeypatch.setattr(tools, "hive_spawn", orig_spawn)

    assert res["ok"] is True, res
    assert res["plan"]["deferred_to_coordinator"] is True
    assert res["team"]["lanes"] == [], f"phantom lanes leaked: {res['team']}"
    assert res["team"]["judges"] == [], f"phantom judges leaked: {res['team']}"
    assert res["team"].get("planned_by") == "coordinator", res["team"]
    assert "interaction_mode_contract" not in res
    assert "proactive_suggestions_contract" not in res
    assert isinstance(res.get("interaction_mode"), str)
    assert isinstance(res.get("proactive_suggestions"), str)
    assert res["wait"] is False
    assert "end your turn cleanly" in str(res.get("next") or "").lower()


# ── 7. launch.next matches resolved wait & dispatch outcome ──────────────────


def test_launch_next_matches_resolved_wait_and_dispatch_outcome(env, monkeypatch: pytest.MonkeyPatch) -> None:
    # Interactive async session where auto_team=False (nothing dispatched) must NOT promise auto-wake.
    monkeypatch.setenv("HERMES_SESSION_KEY", "desktop:conv-365a")
    res_async_idle = json.loads(
        tools.hive_scope(
            {
                "action": "launch",
                "goal": "Hold for manual plan",
                "cwd": str(env["proj"]),
                "auto_team": False,
                "wait": False,
            },
            session_id="owner-365a-idle",
        )
    )
    assert res_async_idle["ok"] is True, res_async_idle
    assert res_async_idle["wait"] is False
    assert res_async_idle["dispatch"]["ok"] is False
    assert "automatically wake" not in str(res_async_idle.get("next") or "").lower(), res_async_idle["next"]

    # Sync launch (wait=True) where nothing was dispatched must NOT claim team is running in-tool.
    res_sync_idle = json.loads(
        tools.hive_scope(
            {
                "action": "launch",
                "goal": "Hold for manual sync plan",
                "cwd": str(env["proj"]),
                "auto_team": False,
                "wait": True,
            },
            session_id="owner-365a-sync-idle",
        )
    )
    assert res_sync_idle["ok"] is True, res_sync_idle
    assert res_sync_idle["wait"] is True
    assert res_sync_idle["dispatch"]["ok"] is False
    assert "running in-tool" not in str(res_sync_idle.get("next") or "").lower(), res_sync_idle["next"]
