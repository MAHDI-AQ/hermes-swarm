"""v0.36.4 Lane C — De-slop hooks, wakes, outer-loop messages & plugin.yaml copy."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import bus  # noqa: E402
from _hooks import pre_llm as hooks_pre_llm  # noqa: E402
from _hooks import pre_tool as hooks_pre_tool  # noqa: E402
from _hooks import state as hooks_state  # noqa: E402
from _runner import outer_loop  # noqa: E402
from _runner import wake_steer  # noqa: E402


def test_state_and_pre_llm_plain_orchestrator_copy() -> None:
    for name in (
        "_SWARM_DISCOVERY_BLOCK_MSG",
        "_PRIMARY_VISION_BLOCK_MSG",
        "_PRIMARY_SPAWN_COORD_BLOCK_MSG",
        "_DYNAMIC_SWARM_REMINDER",
    ):
        txt = getattr(hooks_state, name)
        assert "Vision-Only Primary" not in txt, f"{name} still has jargon"
        assert "Primary (orchestrator)" in txt, f"{name} missing plain role label"

    assert "goal=<verbatim goal>" not in hooks_state._DYNAMIC_SWARM_REMINDER
    assert "goal=<1-3 sentence goal, <=1 KB>" in hooks_state._DYNAMIC_SWARM_REMINDER
    assert "to='@coordinator'" in hooks_state._DYNAMIC_POST_CLOSE_REMINDER
    assert "to='coordinator'" not in hooks_state._DYNAMIC_POST_CLOSE_REMINDER

    assert "Vision-Only Primary" not in hooks_pre_llm._ROOT_PROMPT_PREFIX
    assert hooks_pre_llm._ROOT_PROMPT_PREFIX.startswith("You are Primary (orchestrator):")
    assert len(hooks_pre_llm._ROOT_PROMPT_PREFIX) <= 1080


def test_delegation_provider_role_descriptions_include_stewards_and_plain_english() -> None:
    desc = hooks_pre_llm._delegation_role_profile_description()
    assert "coordinator" in desc
    assert "coder" in desc
    assert "verifier" in desc
    for steward in ("kaizen", "cartographer", "coach", "calibrator", "alchemist", "warden"):
        assert steward in desc, f"missing steward role {steward}"
    low = desc.lower()
    assert "maintenance" in low and "read-only" in low


def test_pre_tool_messages_de_slopped() -> None:
    assert "Vision-Only Primary" not in hooks_pre_tool._PRIMARY_SCOPE_UNRESOLVED_BLOCK_MSG
    assert "Primary (orchestrator)" in hooks_pre_tool._PRIMARY_SCOPE_UNRESOLVED_BLOCK_MSG

    stale_msg = hooks_pre_tool._claim_fence_block_message(
        {
            "item": "src/app.py",
            "error_code": "stale_lease_gen",
            "holder": "peer-1",
            "caller_lease_gen": 1,
            "observed_lease_gen": 2,
            "action": "claim",
        },
        project_root="",
    )
    assert "stale_lease_gen" not in stale_msg
    assert "superseded" in stale_msg.lower() or "outdated" in stale_msg.lower()

    not_held_msg = hooks_pre_tool._claim_fence_block_message(
        {
            "item": "src/app.py",
            "error_code": "claim_not_held",
            "holder": "peer-1",
            "newer_records": 1,
        },
        project_root="",
    )
    assert "claim_not_held" not in not_held_msg

    class _Posture:
        rule = "swarm:unknown-tool:mutating"
        reason = "third-party tool"

    unk_msg = hooks_pre_tool._unknown_tool_block_message(
        {"name": "mcp__demo__run", "posture": _Posture()},
        "verifier",
        why="Role 'verifier' is read-only.",
    )
    assert "(rule " not in unk_msg
    assert "readOnlyHint" not in unk_msg

    pre_tool_src = (REPO_ROOT / "_hooks" / "pre_tool.py").read_text(encoding="utf-8")
    assert "`cd {wt_raw} && ...`" not in pre_tool_src
    assert "log the ruled-out hypothesis in NOTES.md" not in pre_tool_src
    assert "Active wait=True baton scope is running" not in pre_tool_src
    assert "A swarm run is already waiting for completion" in pre_tool_src
    assert "A Vision-Only Primary never runs" not in pre_tool_src
    assert "Read-only role '{role_lbl}'" in pre_tool_src
    assert 'role_lbl = "test-author (read-only on repo)"' in pre_tool_src
    assert "to='@parent'" not in pre_tool_src


def test_wake_steer_calm_plain_messages() -> None:
    line = wake_steer._format_wake_message(
        {"sender_name": "worker", "kind": "discovery_alert", "body": "Found a schema mismatch"},
        directive=True,
    )
    assert "Hold On!" not in line
    assert "Notice:" in line

    ws_src = (REPO_ROOT / "_runner" / "wake_steer.py").read_text(encoding="utf-8")
    assert "⚠️ Hold On! " not in ws_src
    assert "Ping (1-turn micro-question):" not in ws_src
    assert "Quick question (answer in one turn, then resume your current step)" in ws_src
    assert "Priority directives (obey these before anything else):" not in ws_src
    assert "Priority updates:\\n" in ws_src
    assert "[Wake Breaker]" not in ws_src
    assert "[Wake Breaker in " not in ws_src
    assert "[Wake limit reached]" in ws_src
    assert "stopped/suspended" not in ws_src


def test_outer_loop_completion_receipt_verified_flag_matches_arg(tmp_path: Path) -> None:
    db_path = tmp_path / "bus.db"
    conn = bus.connect(db_path)
    try:
        bus.scope_open(
            conn,
            root_swarm_id="sc-unverified",
            owner_session="owner-1",
            tier="B",
            vision_anchor={"goal": "Test receipt verified flag"},
            loop_spec={},
            scope_id="sc-unverified",
        )
        scope = bus.scope_get(conn, "sc-unverified")
        assert scope is not None
        receipt = outer_loop._baton_record_completion_receipt(
            conn,
            scope,
            "sc-unverified",
            project_root=str(tmp_path),
            integration={"ok": True, "mode": "none"},
            verdict_text="Closed without independent verification.",
            closed_by="primary",
            verified=False,
        )
        assert receipt["verified"] is False
        row = conn.execute(
            "SELECT meta_json, body FROM artifacts WHERE scope_id=? AND name='completion-receipt.json' ORDER BY id DESC LIMIT 1",
            ("sc-unverified",),
        ).fetchone()
        assert row is not None
        meta = json.loads(row["meta_json"])
        assert meta["verified"] is False
        body = json.loads(row["body"])
        assert body["verified"] is False
    finally:
        bus.close_pooled(str(db_path))


def test_outer_loop_messages_and_morning_digest(tmp_path: Path) -> None:
    ol_src = (REPO_ROOT / "_runner" / "outer_loop.py").read_text(encoding="utf-8")
    for banned in (
        "Python baton engine",
        "The Python baton continues",
        "[Baton] Integration blocked",
        "P3 pocket verified:",
        "[Campaign epoch rollover:",
        "do not churn on unrelated polish",
    ):
        assert banned not in ol_src, f"outer_loop.py still contains {banned!r}"

    db_path = tmp_path / "digest.db"
    conn = bus.connect(db_path)
    try:
        unpriced = outer_loop._campaign_round_digest(
            conn,
            {"campaign_id": "c-1", "goal": "Audit", "total_cost_usd": 0.0, "max_cost_usd": 0.0, "max_epochs": 3},
            epoch_num=1,
            next_epoch=2,
            headline="Round finished",
        )
        assert "uncapped" not in unpriced
        assert "$0.00 / uncapped" not in unpriced
        assert "Cost: unpriced" in unpriced or "**Cost:** unpriced" in unpriced

        capped = outer_loop._campaign_round_digest(
            conn,
            {"campaign_id": "c-2", "goal": "Audit", "total_cost_usd": 1.25, "max_cost_usd": 5.0, "max_epochs": 3},
            epoch_num=1,
            next_epoch=1,
            headline="Round done",
        )
        assert "$1.25 / $5.00" in capped
    finally:
        bus.close_pooled(str(db_path))


def test_plugin_yaml_non_quick_copy_cleaned_and_schema_preserved() -> None:
    manifest = yaml.safe_load((REPO_ROOT / "plugin.yaml").read_text(encoding="utf-8"))
    assert str(manifest["version"]).startswith("0.")
    schema = manifest["config_schema"]
    assert "concierge" not in schema["proactive_suggestions"]["description"].lower()
    assert "steward guild" not in schema["rsi_mode"]["description"].lower()
    assert "steward guild" not in schema["rsi_max_budget_share"]["description"].lower()
    assert "tier-1 maker" not in schema["maker_soft_tool_call_reminder"]["label"].lower()
    assert "tier-1 maker" not in schema["maker_hard_max_tool_calls"]["label"].lower()
    assert "playbooks.db" not in schema["playbooks_opt_in"]["description"]
    assert "MEMORY.md" not in schema["playbooks_opt_in"]["description"]
    assert "advanced-delegation" not in schema["auto_model_routing"]["description"]
    assert "advanced-delegation" not in schema["delegation_provider_opt_in"]["description"]
    assert "finished agents" in schema["collapse_completed_threshold"]["description"].lower()
