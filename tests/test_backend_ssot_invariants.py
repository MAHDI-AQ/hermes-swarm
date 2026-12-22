"""Permanent Slop Radar #4: Cross-surface backend SSOT invariant checks.

Guards canonical contracts across ``_bus``, ``_policies``, ``_hooks``, ``_runner``,
``_tools``, ``_board``, and ``dashboard`` against silent split-brain regressions.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import bus  # noqa: E402
import schemas  # noqa: E402
from _board import steps_overview as _so  # noqa: E402
from _hooks import lifecycle as _lc  # noqa: E402
from _policies import profiles as _prof  # noqa: E402
from _runner import packets as _pkts  # noqa: E402
from _runner import parallel_verify as _pv  # noqa: E402
from _tools import scope as _tscope  # noqa: E402


def test_role_sets_share_single_policies_profiles_ssot():
    """Lock 5: schemas, packets, and parallel_verify MUST reference identical role frozensets."""
    assert _pkts._COORDINATOR_ROLE_NAMES == _prof.COORDINATOR_ROLE_NAMES
    assert _pkts._JUDGE_ROLE_NAMES == _prof.JUDGE_ROLE_NAMES
    assert _pkts._HELPER_ROLE_NAMES == _prof.HELPER_ROLE_NAMES
    assert _pv._COORDINATOR_ROLE_NAMES == _prof.COORDINATOR_ROLE_NAMES
    assert _pv._JUDGE_ROLE_NAMES == _prof.JUDGE_ROLE_NAMES
    assert len(_prof.HELPER_ROLE_NAMES) == len(set(_prof.HELPER_ROLE_NAMES))
    # Schemas references the same SSOT constants cleanly.
    assert schemas._MANAGER_ROLE_NAMES == _prof.MANAGER_ROLE_NAMES
    assert schemas._JUDGE_ROLE_NAMES == _prof.JUDGE_ROLE_NAMES


def test_transient_interrupt_and_user_pause_ssot_parity():
    """Lock 2: _bus, _hooks, _tools, and _board MUST agree on every pause/interrupt reason."""
    cases = {
        "interrupted_during_api_call": True,
        "interrupted_during_tool_wait": True,
        "api_error": True,
        "timeout": True,
        "timed_out": True,
        "rate_limit": True,
        "connection_error": True,
        "stream_drop": True,
        "network_error": True,
        "overloaded": True,
        "user_stop": False,
        "/stop": False,
        "session_deleted": False,
        "": False,
    }
    for reason, expected in cases.items():
        assert bus.is_transient_interrupt_reason(reason) is expected, reason
        assert _lc.is_transient_interrupt_reason(reason) is expected, reason
        assert _tscope._is_transient_interrupt_reason(reason) is expected, reason
        assert _so._is_transient_interrupt_reason(reason) is expected, reason

    # User-owned pause SSOT: ONLY genuine user stops return True.
    assert bus.is_user_owned_pause({"user_stopped": True, "suspended": True, "suspended_by": "user"}) is True
    assert bus.is_user_owned_pause({"user_stopped": True, "user_stopped_reason": "interrupted_during_api_call"}) is False
    assert bus.is_user_owned_pause({"suspended": True, "suspended_by": "system"}) is False
    assert bus.is_user_owned_pause({"suspended": True, "suspended_by": "watchdog"}) is False
    assert bus.is_user_owned_pause({"suspended": True, "suspended_by": "provider"}) is False
    assert bus.is_user_owned_pause({"suspended": True, "suspended_by": "budget"}) is False
    assert bus.is_user_owned_pause({"suspended": True, "suspend_reason": "workspace_missing"}) is False


def test_build_budget_summary_authoritative_token_summary_and_canonical_cost_status(tmp_path: Path):
    """Lock 3: authoritative token_summary overrides stale budget_json; cost_status is strictly priced|unknown."""
    conn = bus.connect(str(tmp_path / "swarm_bus.db"), pooled=False)
    try:
        sc = "sw-ssot-bud"
        bus.scope_open(conn, root_swarm_id=sc, owner_session="owner-1")
        stale = {"usage": {"tokens": 99_000_000, "uncached_tokens": 9_000_000, "cost_status": "reported"}}
        conn.execute("UPDATE scopes SET budget_json=? WHERE scope_id=?", (json.dumps(stale), sc))
        conn.commit()
        auth_ts = {
            "input_tokens": 1200,
            "output_tokens": 300,
            "cache_read_tokens": 5000,
            "cache_write_tokens": 400,
            "reasoning_tokens": 150,
            "estimated_cost_usd": 0.0,
            "cost_status": "unknown",
        }
        b_bus = bus.build_budget_summary(conn, sc, token_summary=auth_ts)
        b_board = _so._build_budget_summary(bus.scope_get(conn, sc), token_summary=auth_ts, conn=conn)
        for label, b in (("bus", b_bus), ("board", b_board)):
            assert b["usage"]["uncached_tokens"] == 1500, label
            assert b["usage"]["cache_read_tokens"] == 5000, label
            assert b["usage"]["cache_write_tokens"] == 400, label
            assert b["usage"]["reasoning_tokens"] == 150, label
            assert b["usage"]["tokens"] == 6900, label
            assert b["cost_status"] in ("priced", "unknown"), label
            assert b["cost_status"] == "unknown", label
            assert "budget_frozen" in b, label
            assert "reserve_locked" in b, label

        # Legacy "reported" cost_status with $0 cost stays honest "unknown" (v0.36.1+).
        b_legacy_zero = bus.build_budget_summary(conn, sc)
        assert b_legacy_zero["cost_status"] == "unknown"

        # Legacy "reported" cost_status with positive cost_usd normalizes to "priced".
        stale_pos = {"usage": {"tokens": 99_000_000, "uncached_tokens": 9_000_000, "cost_usd": 0.01, "cost_status": "reported"}}
        conn.execute("UPDATE scopes SET budget_json=? WHERE scope_id=?", (json.dumps(stale_pos), sc))
        conn.commit()
        b_legacy = bus.build_budget_summary(conn, sc)
        assert b_legacy["cost_status"] == "priced"
    finally:
        conn.close()


def test_step_control_ssot_wired_into_tools_and_dashboard():
    """Lock 1: _tools/scope.py and dashboard/routes_write.py both delegate to bus.step_control."""
    assert callable(bus.step_control)
    assert set(bus.STEP_CONTROL_OPS) == {
        "skip", "cancel", "reset_attempts", "unblock", "reset", "retry", "pause", "resume", "dispatch"
    }
    tools_src = (ROOT / "_tools" / "scope.py").read_text(encoding="utf-8")
    dash_src = (ROOT / "dashboard" / "routes_write.py").read_text(encoding="utf-8")
    assert "step_control(" in tools_src
    assert ('getattr(bus_mod, "step_control"' in dash_src) or ("step_control(" in dash_src)
    # Dashboard step_control fallback must never drop scope_id from WHERE clause.
    assert not re.search(r"UPDATE\s+steps\s+SET\s+[^\"']+WHERE\s+step_id\s*=", dash_src, re.IGNORECASE)


def test_no_substring_verdict_matching_in_core_runners_or_bus():
    """EL-12: forbid substring ``\"PASS\" in`` / ``\"FAIL\" in`` checks in canonical verdict gates."""
    targets = [
        ROOT / "_bus" / "autonomic.py",
        ROOT / "_runner" / "outer_loop.py",
    ]
    bad_re = re.compile(r'["\'](?:PASS|FAIL)["\']\s+in\s+[^#\n]*verdict', re.IGNORECASE)
    hits: list[str] = []
    for fp in targets:
        for idx, line in enumerate(fp.read_text(encoding="utf-8").splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            if bad_re.search(stripped):
                hits.append(f"{fp.name}:{idx}: {stripped}")
    assert hits == [], f"EL-12 substring verdict matches found: {hits}"
