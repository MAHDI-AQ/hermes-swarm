"""Iteration 9-D tests: v0.33.1 board parity (token_summary authority, unified stopped counts, transient interrupts)."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def _mods():
    import board_state
    import bus
    from _board import steps_overview

    return {"bus": bus, "board_state": board_state, "steps_overview": steps_overview}


def test_9d_authoritative_token_summary_matches_footer_without_budget_json_inflation():
    m = _mods()
    # Stale/inflated budget_json.usage (39.96M) vs authoritative token_summary (39.738M)
    bs = m["steps_overview"]._build_budget_summary(
        {
            "scope_id": "sw-tok",
            "budget_json": json.dumps(
                {
                    "limits": {},
                    "usage": {
                        "tokens": 39959382,
                        "uncached_tokens": 2052407,
                        "cache_read_tokens": 37555553,
                        "reasoning_tokens": 351422,
                        "cost_usd": 0.0,
                    },
                }
            ),
        },
        token_summary={
            "input_tokens": 1494066,
            "output_tokens": 634726,
            "cache_read_tokens": 37609208,
            "cache_write_tokens": 0,
            "reasoning_tokens": 0,
        },
        cost_usd=0.0,
    )
    # Must match token_summary exactly (not max() with 39,959,382!)
    expected_uncached = 1494066 + 634726
    expected_total = expected_uncached + 37609208
    assert bs["usage"]["uncached_tokens"] == expected_uncached
    assert bs["usage"]["tokens"] == expected_total
    assert bs["usage"]["tokens"] != 39959382
    assert bs["usage"]["reasoning_tokens"] == 351422

    # When token_summary is empty, falls back cleanly to budget_json.usage
    bs_fb = m["steps_overview"]._build_budget_summary(
        {
            "scope_id": "sw-tok-fb",
            "budget_json": json.dumps(
                {"limits": {}, "usage": {"tokens": 5000, "uncached_tokens": 2000, "cache_read_tokens": 3000}}
            ),
        },
        token_summary={},
    )
    assert bs_fb["usage"]["tokens"] == 5000
    assert bs_fb["usage"]["uncached_tokens"] == 2000


def test_9d_unified_stopped_counts_exclude_placeholders_superseded_and_orch_skipped(tmp_path: Path):
    m = _mods()
    conn = m["bus"].connect(tmp_path / "swarm_bus.db")
    try:
        m["bus"].scope_open(conn, root_swarm_id="sw-stop", owner_session="sess_owner", tier="B", vision_anchor="Echo Blade", scope_id="sw-stop")
        conn.execute(
            "UPDATE scopes SET loop_spec_json=? WHERE scope_id='sw-stop'",
            (json.dumps({"suspended": True, "suspend_reason": "paused", "suspended_ts": time.time()}),),
        )
        # 3 auto-placeholder skipped steps (unassigned -> excluded!)
        for nm, rp in (("coder-1", "coder"), ("coder-2", "coder"), ("verifier-1", "verifier")):
            conn.execute(
                "INSERT INTO steps(scope_id, name, role_profile, kind, status, attempt, max_attempts, work_packet_json) "
                "VALUES ('sw-stop', ?, ?, 'lane', 'skipped', 1, 1, ?)",
                (nm, rp, json.dumps({"auto_placeholder": True})),
            )
        # 1 coordinator skipped step (orch-skipped -> excluded!)
        conn.execute(
            "INSERT INTO steps(scope_id, name, role_profile, kind, status, attempt, max_attempts, work_packet_json) "
            "VALUES ('sw-stop', 'coordinator', 'coordinator', 'lane', 'skipped', 1, 1, '{}')"
        )
        # 1 real superseded step (excluded!)
        conn.execute(
            "INSERT INTO steps(scope_id, name, role_profile, kind, status, attempt, max_attempts, work_packet_json) "
            "VALUES ('sw-stop', 'old-test', 'coder', 'lane', 'skipped', 1, 1, ?)",
            (json.dumps({"superseded_by_step_id": 6}),),
        )
        # 1 real stopped worker step (COUNTED -> 1!)
        conn.execute(
            "INSERT INTO steps(scope_id, name, role_profile, kind, status, attempt, max_attempts, child_session, escalation_json) "
            "VALUES ('sw-stop', 'test', 'coder', 'lane', 'skipped', 1, 1, 'sess_test', ?)",
            (json.dumps({"reason": "interrupted_during_api_call"}),),
        )
        # 3 done worker steps
        for nm in ("sim", "render", "shell"):
            conn.execute(
                "INSERT INTO steps(scope_id, name, role_profile, kind, status, attempt, max_attempts, child_session) "
                "VALUES ('sw-stop', ?, 'coder', 'lane', 'done', 1, 1, ?)",
                (nm, f"sess_{nm}"),
            )
        conn.commit()

        payload, _ = m["board_state"].payload_for(conn, swarm_ref="sw-stop", viewer="sess_owner")
        sp = payload["overview"]["summary_progress"]
        ps = payload["status"]["pause_summary"]
        assert sp["done"] == 3
        assert sp["cancelled"] == 1
        assert [s["name"] for s in ps["stopped_steps"]] == ["test"]
        assert len(ps["stopped_steps"]) == sp["cancelled"]
    finally:
        conn.close()


def test_9d_transient_interrupt_classified_as_paused_provider_not_user_pause():
    m = _mods()
    so = m["steps_overview"]
    assert so._is_transient_interrupt_reason("interrupted_during_api_call") is True
    assert so._is_transient_interrupt_reason("interrupted_during_tool_wait") is True
    assert so._is_transient_interrupt_reason("rate_limit") is True
    assert so._is_transient_interrupt_reason("user_cancelled") is False

    ps = so._compute_pause_summary(
        None,
        "sw-tr",
        active_row={
            "scope_id": "sw-tr",
            "suspended": True,
            "loop_spec": {
                "suspended": True,
                "user_stopped": True,
                "user_stopped_reason": "interrupted_during_api_call",
                "suspended_ts": time.time() - 30,
            },
        },
        root_scope={"scope_id": "sw-tr"},
        steps=[],
        budget_summary={"budget_frozen": False},
        waiting_reason={"code": "scope_suspended", "label": "Swarm is paused"},
        closed=False,
        cancelled=False,
    )
    assert ps["kind"] == "paused_provider"
    assert ps["reason_code"] == "transient_interrupt"
    assert ps["actor"] == "system"
    assert ps["user_owned"] is False
