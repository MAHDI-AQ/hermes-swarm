"""Iteration 8B Lane 8B-D2 regression suite (``plugin.yaml``, ``_hooks/*``, ``skills/swarm/SKILL.md``).

Verifies all locked Iteration 8 contracts hermetically (zero network/LLM calls):
- Contract 3: verifier_green/red_max_tool_calls, maker_soft/hard_max_tool_calls, max_step_turns
              all default to 0 in plugin.yaml, _hooks/state.py, and _hooks/config.py.
- Contract 4: _seat_budget_key is (scope_id, step_id, attempt, canon_sid) so retries start fresh;
              read-only inspection and own-scratch writes are exempt even when cap > 0;
              cap errors report (config_key, used/cap, exact override call).
- Contract 2: cache_read_tokens, cache_write_tokens, reasoning_tokens, total_tokens flow from
              telemetry_budget -> _SCOPE_USAGE_BUFFER.record_delta -> db_conn.flush -> bus writer.
- Audit integrity: _record_audit_event reads _ACTIVE_HOOK_TLS.args for submit_stale_owner
                   when args_obj is omitted (real args_sha256, never sha256('{}')).
- Prompt/Skill budgets: _ROOT_PROMPT_PREFIX <= 1080 chars starting with 'You are the Vision-Only Primary';
                        SKILL.md documents review_paths and live config override.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import bus  # noqa: E402
import runtime_state as rs  # noqa: E402
from _hooks import activity as hooks_activity  # noqa: E402
from _hooks import config as hooks_config  # noqa: E402
from _hooks import db_conn as hooks_db_conn  # noqa: E402
from _hooks import pre_llm as hooks_pre_llm  # noqa: E402
from _hooks import pre_tool as hooks_pre_tool  # noqa: E402
from _hooks import state as hooks_state  # noqa: E402
from _hooks import telemetry_budget as hooks_budget  # noqa: E402
from _hooks import tier3_oracle as hooks_tier3  # noqa: E402


@pytest.fixture
def iter8_env(tmp_path, monkeypatch):
    hermes_home = tmp_path / "hermes_home"
    hermes_home.mkdir(parents=True, exist_ok=True)
    ws = tmp_path / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    db_path = hermes_home / "plugin-data" / "hermes-swarm" / "state" / "swarm_bus.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(hermes_home))
    monkeypatch.setenv("HERMES_SWARM_DB_PATH", str(db_path))
    monkeypatch.setattr(rs, "_DB_PATH_OVERRIDE", str(db_path), raising=False)
    conn = bus.connect(str(db_path))
    try:
        yield hermes_home, ws, db_path, conn
    finally:
        with contextlib.suppress(Exception):
            bus.close_pooled(str(db_path))


def test_contract3_plugin_yaml_and_state_defaults_zero_unlimited():
    manifest = yaml.safe_load((REPO_ROOT / "plugin.yaml").read_text(encoding="utf-8"))
    assert re.fullmatch(r"0\.\d+\.\d+", str(manifest["version"])), manifest["version"]
    cfg = manifest["config_schema"]
    for key in (
        "verifier_green_max_tool_calls",
        "verifier_red_max_tool_calls",
        "maker_soft_tool_call_reminder",
        "maker_hard_max_tool_calls",
        "max_step_turns",
    ):
        assert key in cfg, f"missing {key} in plugin.yaml"
        assert cfg[key]["type"] == "integer"
        assert cfg[key]["min"] == 0
        assert cfg[key]["default"] == 0
        assert hooks_state._RUNTIME_CONFIG_DEFAULTS[key] == 0  # noqa: SLF001

    snap = hooks_config.get_runtime_config_snapshot()
    for key in (
        "verifier_green_max_tool_calls",
        "verifier_red_max_tool_calls",
        "maker_soft_tool_call_reminder",
        "maker_hard_max_tool_calls",
        "max_step_turns",
    ):
        assert snap["values"][key] == 0


def test_contract4_seat_budget_key_is_per_step_and_attempt(iter8_env, monkeypatch):
    _, ws, _, conn = iter8_env
    owner = "sess_i8_owner"
    judge = "sess_i8_judge"
    sc = "sw-i8-seatkey"
    bus.scope_open(conn, root_swarm_id=sc, owner_session=owner, tier="B", vision_anchor="Judge", scope_id=sc, loop_spec={"project_root": str(ws)})
    bus.roster_upsert(conn, sc, judge, role_name="verifier-1", role_profile="verifier", parent_session=owner)
    st_id = bus.step_create(conn, sc, name="verifier-1", role_profile="verifier", work_packet={"objective": "Verify"})
    bus.step_claim_cas(conn, sc, judge, role_name="verifier-1", step_id=st_id)
    hooks_activity._session_coords_set(judge, sc, sc)  # noqa: SLF001
    hooks_pre_tool.reset_seat_budgets_for_tests()
    monkeypatch.setitem(rs._RUNTIME_CONFIG, "verifier_red_max_tool_calls", 1)  # noqa: SLF001

    # Attempt 1: 1st terminal probe allowed, 2nd blocked with actionable config_key + override call.
    assert (
        hooks_pre_tool._check_seat_budgets_and_readonly(  # noqa: SLF001
            judge, (sc, sc), [("terminal", {"command": "pytest -q"})], is_new_call=True
        )
        is None
    )
    blk = hooks_pre_tool._check_seat_budgets_and_readonly(  # noqa: SLF001
        judge, (sc, sc), [("terminal", {"command": "pytest -q"})], is_new_call=True
    )
    assert isinstance(blk, dict) and blk.get("action") == "block"
    msg = str(blk.get("message") or "")
    assert "verifier_red_max_tool_calls: 1/1" in msg
    assert "hive_scope(action='config', op='set', key='verifier_red_max_tool_calls', value=0)" in msg

    # Attempt 2 on the SAME step MUST start fresh at 0 instead of waking up already blocked!
    conn.execute("UPDATE steps SET attempt=2 WHERE scope_id=? AND step_id=?", (sc, st_id))
    conn.commit()
    assert (
        hooks_pre_tool._check_seat_budgets_and_readonly(  # noqa: SLF001
            judge, (sc, sc), [("terminal", {"command": "pytest -q"})], is_new_call=True
        )
        is None
    )
    assert hooks_pre_tool.get_seat_domain_calls(sc, judge) == 2


def test_readonly_inspection_and_own_scratch_exempt_even_when_cap_positive(iter8_env, monkeypatch):
    _, ws, _, conn = iter8_env
    owner = "sess_i8_ex_owner"
    judge = "sess_i8_ex_judge"
    sc = "sw-i8-exempt"
    scratch = ws.parent / "scratch_j"
    scratch.mkdir(parents=True, exist_ok=True)
    bus.scope_open(conn, root_swarm_id=sc, owner_session=owner, tier="B", vision_anchor="Inspect", scope_id=sc, loop_spec={"project_root": str(ws)})
    bus.roster_upsert(conn, sc, judge, role_name="verifier-1", role_profile="verifier", parent_session=owner)
    st_id = bus.step_create(conn, sc, name="verifier-1", role_profile="verifier", work_packet={"objective": "Verify", "scratch_dir": str(scratch)})
    bus.step_claim_cas(conn, sc, judge, role_name="verifier-1", step_id=st_id)
    hooks_activity._session_coords_set(judge, sc, sc)  # noqa: SLF001
    hooks_pre_tool.reset_seat_budgets_for_tests()
    monkeypatch.setitem(rs._RUNTIME_CONFIG, "verifier_red_max_tool_calls", 1)  # noqa: SLF001

    # Exhaust the 1 non-exempt terminal probe slot.
    assert (
        hooks_pre_tool._check_seat_budgets_and_readonly(  # noqa: SLF001
            judge, (sc, sc), [("terminal", {"command": "node --test"})], is_new_call=True
        )
        is None
    )
    # Read-only inspection tools and own-scratch writes MUST remain unblocked even at cap 1/1!
    for t_name, t_args in (
        ("read_file", {"path": str(ws / "a.py")}),
        ("search_files", {"pattern": "TODO"}),
        ("ls", {"path": str(ws)}),
        ("grep", {"pattern": "def "}),
        ("write_file", {"path": str(scratch / "verify.mjs"), "content": "console.log('ok')\n"}),
    ):
        assert (
            hooks_pre_tool._check_seat_budgets_and_readonly(  # noqa: SLF001
                judge, (sc, sc), [(t_name, t_args)], is_new_call=True
            )
            is None
        ), t_name
    # And count stays 1 (exempt calls did not inflate the probe counter).
    assert hooks_pre_tool.get_seat_domain_calls(sc, judge) == 1


def test_contract2_full_token_split_threaded_through_buffer_to_bus(iter8_env, monkeypatch):
    _, _, db_path, conn = iter8_env
    sc = "sw-i8-tokens"
    bus.scope_open(conn, root_swarm_id=sc, owner_session="own_t", tier="B", vision_anchor="Tokens", scope_id=sc)
    captured: list[dict] = []

    def _fake_record(c, scope_id, **kw):
        captured.append({"scope_id": scope_id, **kw})
        return {"ok": True, "status": "ok", "usage": dict(kw), "limits": {}}

    fake_bus = SimpleNamespace(
        **{k: getattr(bus, k) for k in dir(bus) if not k.startswith("__")},
    )
    fake_bus.record_usage_and_check_budget = _fake_record
    monkeypatch.setattr(hooks_db_conn, "_bus_mod", lambda: fake_bus)
    monkeypatch.setattr(rs, "_bus_mod", lambda: fake_bus)
    hooks_db_conn.clear_scope_budget_freeze_ram(sc)
    hooks_db_conn.clear_scope_usage_buffer(sc)

    hooks_budget._check_budget_and_record_span(  # noqa: SLF001
        "own_t",
        (sc, sc),
        hook_point="llm_execution",
        elapsed_s=0.5,
        cost_usd=0.12,
        uncached_tokens=100,
        cache_read_tokens=400,
        cache_write_tokens=50,
        reasoning_tokens=30,
        total_tokens=580,
        force_flush=True,
    )
    assert captured, "expected record_usage_and_check_budget to be called"
    row = captured[-1]
    assert row["uncached_tokens"] == 100
    assert row["cache_read_tokens"] == 400
    assert row["cache_write_tokens"] == 50
    assert row["reasoning_tokens"] == 30
    assert row["total_tokens"] == 580


def test_tier3_audit_event_uses_tls_args_for_submit_stale_owner(iter8_env):
    _, _, _, conn = iter8_env
    sc = "sw-i8-audit"
    bus.scope_open(conn, root_swarm_id=sc, owner_session="own_a", tier="B", vision_anchor="Audit", scope_id=sc)
    payload = {"scope_id": sc, "step_id": 2, "status": "done", "summary": "stale owner probe"}
    expected_sha = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()
    empty_sha = hashlib.sha256(b"{}").hexdigest()
    prev = getattr(hooks_tier3._ACTIVE_HOOK_TLS, "args", None)  # noqa: SLF001
    hooks_tier3._ACTIVE_HOOK_TLS.args = payload  # noqa: SLF001
    try:
        hooks_tier3._record_audit_event(  # noqa: SLF001
            "worker_a",
            (sc, sc),
            event_type="submit_stale_owner",
            tool_name="hive_submit",
            decision="block",
            reason="stale owner",
        )
    finally:
        hooks_tier3._ACTIVE_HOOK_TLS.args = prev  # noqa: SLF001
    r = conn.execute(
        "SELECT args_sha256 FROM audit_chain WHERE scope_id=? AND event_type='submit_stale_owner' ORDER BY seq DESC LIMIT 1",
        (sc,),
    ).fetchone()
    assert r is not None
    assert r["args_sha256"] != empty_sha
    assert r["args_sha256"] == expected_sha


def test_root_prompt_budget_and_skill_mentions_review_paths():
    assert len(hooks_pre_llm._ROOT_PROMPT_PREFIX) <= 1080  # noqa: SLF001
    assert hooks_pre_llm._ROOT_PROMPT_PREFIX.startswith("You are the Vision-Only Primary")  # noqa: SLF001
    skill = (REPO_ROOT / "skills" / "swarm" / "SKILL.md").read_text(encoding="utf-8")
    assert "review_paths" in skill
    assert "action='config'" in skill
