"""Wave 2C regression tests: runner prompts, Stratum-0 leak, common hints/confinement, schemas, hooks."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

PLUGIN_DIR = Path(__file__).resolve().parent.parent
if str(PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR))

import schemas  # noqa: E402
from _hooks import post_tool, telemetry_budget  # noqa: E402
from _runner import hermes_bridge, parallel_verify  # noqa: E402
from _runner.packets import judge, radix  # noqa: E402
from _tools import common  # noqa: E402


# ── 1. Verifier packet: deduplicated diff + Assignment/Specification + outcome= ──


def test_judge_compose_deduplicates_diff_when_bundle_carries_unified_diff():
    big_diff = "\n".join(f"+line {i}" for i in range(400))
    bundle = {
        "diff_stat": " app.py | 400 +",
        "unified_diff": big_diff,
        "builder_test_cmd": "pytest -q",
        "builder_test_rc": 0,
        "builder_test_output": "1 passed",
    }
    prompt = judge.compose(
        {
            "lane_key": "verifier-1",
            "role": "verifier",
            "objective": "Verify app.py meets spec.",
            "diff": big_diff,
            "precomputed_verify_bundle": bundle,
        }
    )
    assert prompt.count("```diff") == 1
    assert "Unified diff (base..candidate):" not in prompt
    assert "Precomputed Verify Bundle" in prompt
    # Assignment and Specification should not both duplicate the exact same objective.
    assert prompt.count("Assignment:\nVerify app.py meets spec.") == 1
    assert "Specification:\n" not in prompt
    # Contradictory verdict= call instruction must be gone.
    assert "hive_submit(verdict=" not in prompt
    assert "hive_submit(outcome=" in prompt


def test_judge_keeps_diff_when_bundle_has_no_unified_diff():
    diff_text = "@@ -1 +1 @@\n-old\n+new"
    bundle = {
        "diff_stat": " app.py | 2 +-",
        "unified_diff": "",
        "builder_test_cmd": "pytest -q",
        "builder_test_rc": 0,
        "builder_test_output": "1 passed",
    }
    prompt = judge.compose(
        {
            "lane_key": "verifier-1",
            "objective": "Check change.",
            "diff": diff_text,
            "precomputed_verify_bundle": bundle,
        }
    )
    assert prompt.count("```diff") == 1
    assert "Unified diff (base..candidate):" in prompt


def test_parallel_verify_render_uses_outcome_not_verdict():
    rendered = parallel_verify.render_verify_bundle(
        {
            "diff_stat": "x.py | 1 +",
            "unified_diff": "+x = 1",
            "builder_test_cmd": "pytest",
            "builder_test_rc": 0,
            "builder_test_output": "ok",
        }
    )
    assert "hive_submit(verdict=" not in rendered
    assert "hive_submit(outcome=" in rendered


def test_judge_fallback_bundle_renderer_uses_outcome_not_verdict():
    with patch.object(judge, "_parallel_verify_module", return_value=None):
        rendered = judge._render_precomputed_bundle(
            {
                "diff_stat": "x.py | 1 +",
                "unified_diff": "+x = 1",
            }
        )
    assert "hive_submit(verdict=" not in rendered
    assert "hive_submit(outcome=" in rendered


# ── 2. hermes_bridge Stratum-0 leak fix ───────────────────────────────────────


def test_hermes_bridge_omits_full_schemas_for_restricted_seats():
    base_ctx = "Do the narrow verification step."
    judge_kw = hermes_bridge._build_child_kwargs(
        goal="verify",
        context=base_ctx,
        toolsets=["swarm-leaf"],
        model=None,
        parent_agent=None,
        role="judge",
    )
    assert radix.RADIX_STRATUM0_MARKER in judge_kw["context"]
    assert "Canonical hive_* tool schemas" not in judge_kw["context"]
    assert '"name":"hive_scope"' not in judge_kw["context"]

    # Pre-attached Stratum-0 dump is also stripped for restricted child seats.
    with_dump = radix.stratum0_block(include_schemas=True) + "\n\n" + base_ctx
    helper_kw = hermes_bridge._build_child_kwargs(
        goal="help",
        context=with_dump,
        toolsets=["terminal"],
        model=None,
        parent_agent=None,
        role="helper",
    )
    assert radix.RADIX_STRATUM0_MARKER in helper_kw["context"]
    assert "Canonical hive_* tool schemas" not in helper_kw["context"]
    assert base_ctx in helper_kw["context"]

    # Default direct helper call keeps backward compatibility with full Stratum-0 prefix.
    pref = hermes_bridge._radix_context_prefix("hello")
    assert pref.startswith(radix.RADIX_STRATUM0_MARKER)
    assert "Canonical hive_* tool schemas" in pref


def test_hermes_bridge_keeps_byte_identical_s0_across_manager_seat():
    mgr_kw = hermes_bridge._build_child_kwargs(
        goal="coordinate",
        context="Coordinate the team.",
        toolsets=["swarm-leaf", "swarm-collab", "swarm-manage"],
        model=None,
        parent_agent=None,
        role="coordinator",
    )
    # Iteration 1D: include_schemas=False on ALL child seats so @coordinator and workers share byte-identical S0.
    assert radix.RADIX_STRATUM0_MARKER in mgr_kw["context"]
    assert "Canonical hive_* tool schemas" not in mgr_kw["context"]


# ── 3. _tools/common.py: _NEXT_HINTS + image_handoff_blocks confinement ───────


def test_next_hints_reference_real_actions():
    assert "action='dag'" in common._NEXT_HINTS["not_found"]
    assert "action='list'" not in common._NEXT_HINTS["not_found"]
    assert "action='lease', op='release'" in common._NEXT_HINTS["conflict"]
    assert "claim_release" not in common._NEXT_HINTS["conflict"]
    assert "action='budget'" in common._NEXT_HINTS["budget_exceeded"]
    assert "action='unfreeze'" in common._NEXT_HINTS["budget_exceeded"]
    assert "action='set_limits'" in common._NEXT_HINTS["budget_exceeded"]


def test_image_handoff_blocks_enforces_path_confinement(tmp_path):
    ws = tmp_path / "workspace"
    ws.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    inside_png = ws / "ok.png"
    inside_png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"1" * 16)
    outside_png = outside / "secret.png"
    outside_png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"2" * 16)
    traversal = str(ws / ".." / "outside" / "secret.png")

    vision_profile = {"allowed_toolsets": ("vision",)}
    res = common.image_handoff_blocks(
        [str(inside_png), str(outside_png), traversal],
        profile=vision_profile,
        allowed_roots=[ws],
    )
    assert len(res["images"]) == 1
    assert Path(res["paths"][0]).resolve() == inside_png.resolve()
    assert len(res["hints"]) == 1  # rejected paths must not leak vision_analyze hints
    reasons = {item["reason"] for item in res["skipped"]}
    assert "path_outside_allowed_roots" in reasons
    assert "path_traversal_rejected" in reasons


def test_image_handoff_blocks_rejects_sensitive_dir(tmp_path):
    ssh_dir = tmp_path / ".ssh"
    ssh_dir.mkdir()
    fake_img = ssh_dir / "key.png"
    fake_img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"3" * 16)
    res = common.image_handoff_blocks(
        [str(fake_img)],
        profile={"allowed_toolsets": ("vision",)},
        allowed_roots=[tmp_path],
    )
    assert res["images"] == []
    assert res["hints"] == []
    assert res["skipped"][0]["reason"] == "path_outside_allowed_roots"


# ── 4. schemas.py parameter parity ────────────────────────────────────────────


def test_schemas_parity_for_submit_task_scope():
    # Cold-chat diet budgets stay strictly enforced on PUBLIC_SCHEMAS while additionalProperties
    # stays open (Loose-In) so handlers accept secondary/inline kwargs.
    for schema in (schemas.HIVE_SUBMIT, schemas.HIVE_TASK, schemas.HIVE_SCOPE):
        assert schema["parameters"].get("additionalProperties") is not False

    assert len(schemas.HIVE_SUBMIT["parameters"]["properties"]) == 20
    assert len(schemas.HIVE_TASK["parameters"]["properties"]) == 25
    assert len(schemas.HIVE_SCOPE["parameters"]["properties"]) == 25

    # Inline submit props and request_helper remain advertised in seat micro-schemas.
    micro_submit_props = schemas.MICRO_SUBMIT["parameters"]["properties"]
    for key in ("outcome", "summary", "artifacts", "facts", "checklist_completed", "handoff"):
        assert key in micro_submit_props, f"missing MICRO_SUBMIT prop: {key}"

    micro_task_props = schemas.MICRO_TASK["parameters"]["properties"]
    assert "request_helper" in micro_task_props["action"]["enum"]
    for key in ("helper", "brief"):
        assert key in micro_task_props, f"missing MICRO_TASK prop: {key}"

    # Verify micro schemas remain strictly under token budget.
    for seat, names in schemas.SEAT_MICRO_SCHEMAS.items():
        bundle = [schemas.MICRO_SCHEMAS[n] for n in names]
        assert schemas.estimate_schema_tokens(bundle) < schemas.MICRO_SCHEMA_MAX_TOKENS, seat

    # Canonical schema JSON stays deterministic and contains all 9 tools.
    parsed = json.loads(schemas.canonical_tool_schema_json())
    assert len(parsed) == 9


# ── 5. _hooks/post_tool.py cold-path fast no-op & _hooks/telemetry_budget.py ──


def test_post_tool_cold_session_skips_shell_ast_and_integrity_checks():
    with (
        patch.object(post_tool._rs, "_resolve_swarm_coords", return_value=None),
        patch.object(post_tool._policies, "is_workspace_write_entry") as mock_write,
        patch.object(post_tool._ig, "_is_mutating_terminal") as mock_mut,
        patch.object(post_tool, "note_tool_after_submit") as mock_note,
        patch.object(post_tool, "_project_root_integrity_check") as mock_integrity,
    ):
        post_tool._on_post_tool_call(
            tool_name="terminal",
            args={"command": "echo hi"},
            result={"output": "hi"},
            session_id="cold-session-no-swarm",
            tool_call_id="tc-1",
        )
    mock_write.assert_not_called()
    mock_mut.assert_not_called()
    mock_note.assert_not_called()
    mock_integrity.assert_not_called()


def test_post_tool_git_sha_skips_subprocess_without_dot_git(tmp_path):
    plain_dir = tmp_path / "no-git-here"
    plain_dir.mkdir()
    with (
        patch.object(post_tool._rs, "_bus_mod", return_value=None),
        patch.object(post_tool.subprocess, "run") as mock_run,
    ):
        sha = post_tool._compute_git_tree_sha(str(plain_dir))
    assert sha.startswith("nogit:")
    mock_run.assert_not_called()


def test_telemetry_budget_single_pass_cost_and_cold_noop():
    # Cold session must return immediately without touching cost pricing.
    with (
        patch.object(telemetry_budget._rs, "_is_in_ram_swarm_maps", return_value=False),
        patch.object(telemetry_budget._rs, "_is_known_cold_session", return_value=True),
        patch.object(telemetry_budget, "compute_cost_breakdown") as mock_breakdown,
    ):
        telemetry_budget._on_post_api_request(
            session_id="cold-api-session",
            model="synthetic-model",
            provider="synthetic-provider",
            usage={"input_tokens": 100, "output_tokens": 10},
        )
    mock_breakdown.assert_not_called()

    # Active session with reported cost must NOT call redundant _compute_api_request_cost_usd or extra price_usage_via_host.
    entry_store: dict = {
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "reasoning_tokens": 0,
        "api_calls": 0,
        "calls": 0,
        "cost_usd": 0.0,
        "reported_cost_usd": 0.0,
        "estimated_api_equiv_usd": 0.0,
    }
    with (
        patch.object(telemetry_budget._rs, "_is_in_ram_swarm_maps", return_value=True),
        patch.object(telemetry_budget._rs, "_resolve_telemetry_target", return_value=("sw-1", "sc-1", 1, "sess-1")),
        patch.object(telemetry_budget, "compute_cost_breakdown", return_value={
            "reported_cost_usd": 0.123,
            "estimated_api_equiv_usd": 0.15,
            "cost_basis": "reported",
        }) as mock_bd,
        patch.object(telemetry_budget._rs, "_compute_api_request_cost_usd") as mock_redundant_cost,
        patch.object(telemetry_budget, "price_usage_via_host") as mock_redundant_host,
        patch.object(telemetry_budget._rs, "_telemetry_entry", return_value=entry_store),
        patch.object(telemetry_budget._rs, "_bump_live_rev", return_value=1),
        patch.object(telemetry_budget._rs, "_publish_telemetry_delta"),
        patch.object(telemetry_budget, "_record_finops_request_usage"),
        patch.object(telemetry_budget, "_check_budget_and_record_span", return_value=""),
        patch.object(telemetry_budget, "_note_post_api_budget"),
    ):
        telemetry_budget._on_post_api_request(
            session_id="sess-1",
            model="synthetic-model",
            provider="synthetic-provider",
            usage={"input_tokens": 50, "output_tokens": 5, "cost_usd": 0.123},
        )
    mock_bd.assert_called_once()
    mock_redundant_cost.assert_not_called()
    mock_redundant_host.assert_not_called()
    assert entry_store["cost_usd"] == pytest.approx(0.123)
    assert entry_store["reported_cost_usd"] == pytest.approx(0.123)
