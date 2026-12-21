"""Wave ZS-W1 (Lane W1-C) tests: AUX-01 crash, AUX-02 fix_examples, PSG-01/02/05, Lock 5 role SSOT, step_control."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from _kit import load

bus = load("bus")
tools = load("tools")
schemas = load("schemas")
p_cfg = load("_policies.config")
p_prof = load("_policies.profiles")
t_scope = load("_tools.scope")
t_common = load("_tools.common")
r_packets = load("_runner.packets")
r_pv = load("_runner.parallel_verify")
r_wp = load("_runner.work_packet")


class _Ctx:
    def __init__(self, cwd: Path):
        self._cwd = str(cwd)
        self.config: dict[str, Any] = {}

    def get_config(self, key: str, default: Any = None) -> Any:
        return self.config.get(key, default)

    def session_cwd(self) -> str:
        return self._cwd


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    hh = tmp_path / "hermes-home"
    hh.mkdir(parents=True, exist_ok=True)
    proj = tmp_path / "proj"
    proj.mkdir(parents=True, exist_ok=True)
    db_path = hh / "plugin-data" / "swarm-bus" / "swarm_bus.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(hh))
    monkeypatch.setenv("HERMES_SWARM_DB_PATH", str(db_path))
    monkeypatch.setenv("SWARM_WORKSPACE_ROOT", str(proj))
    monkeypatch.delenv("HERMES_SWARM_OPT_IN", raising=False)
    monkeypatch.setattr(tools, "_db_path", lambda: str(db_path))
    conn = bus.connect(str(db_path))
    ctx = _Ctx(proj)
    old_ctx = tools.get_ctx() if hasattr(tools, "get_ctx") else None
    if hasattr(tools, "set_ctx"):
        tools.set_ctx(ctx)
    try:
        yield {"conn": conn, "db_path": db_path, "proj": proj, "ctx": ctx}
    finally:
        if hasattr(tools, "set_ctx"):
            tools.set_ctx(old_ctx)
        conn.close()
        bus.close_pooled(str(db_path))


def _open_squad(env: dict[str, Any]) -> tuple[str, int]:
    conn = env["conn"]
    sid = "sw-w1c"
    bus.scope_open(conn, root_swarm_id=sid, owner_session="owner_w1c", vision_anchor="w1c contract test")
    bus.roster_upsert(conn, sid, "c_lead", role_name="coordinator", role_profile="coordinator", parent_session="owner_w1c", state="waiting")
    bus.roster_upsert(conn, sid, "w_dev", role_name="dev", role_profile="coder", parent_session="c_lead", state="active")
    st = bus.step_create(conn, sid, "dev", role_profile="coder", lane_key="dev")
    conn.commit()
    return sid, int(st)


# ── [AUX-01] No TypeError when scope_id passed in kwargs ─────────────────────


def test_aux01_sovereign_actions_accept_scope_id_kwarg_without_typeerror(env):
    sid, st_id = _open_squad(env)
    for args in (
        {"action": "budget", "scope_id": sid},
        {"action": "limits", "scope_id": sid},
        {"action": "inspect", "scope_id": sid},
        {"action": "set_limits", "scope_id": sid, "max_tokens": 0},
        {"action": "unfreeze", "scope_id": sid, "resume": False},
        {"action": "config", "scope_id": sid, "op": "get"},
        {"action": "plugin_config", "scope_id": sid, "op": "get"},
        {"action": "step_control", "scope_id": sid, "step_id": st_id, "op": "pause"},
        {"action": "member_control", "scope_id": sid, "member": "dev", "op": "pause"},
    ):
        res = json.loads(tools.hive_scope(args, session_id="owner_w1c", scope_id=sid))
        assert res["ok"] is True, (args, res)


# ── [AUX-02] Tool-aware fix_example mapping ──────────────────────────────────


def test_aux02_fix_example_is_tool_aware():
    ex_scope = json.loads(t_common._fix_example_for("not found", "not_found", {"tool": "hive_scope"}))
    assert ex_scope.get("action") == "status", ex_scope
    ex_task = json.loads(t_common._fix_example_for("no scope", "no_scope", {"tool": "hive_task"}))
    assert ex_task.get("action") == "dag", ex_task
    ex_unauth = json.loads(t_common._fix_example_for("unauthorized", "unauthorized", {}))
    assert ex_unauth.get("kind") == "need_decision", ex_unauth
    for tool_name in (
        "hive_scope", "hive_task", "hive_post", "hive_inbox",
        "hive_submit", "hive_memory", "hive_artifact", "hive_review", "hive_spawn",
    ):
        raw = t_common._fix_example_for("unknown failure", "unknown_code", {"tool": tool_name})
        assert isinstance(json.loads(raw), dict), tool_name


# ── [AUX-11] dropped_keys on _cap_scope_response_json ────────────────────────


def test_aux11_cap_scope_response_reports_dropped_keys():
    payload = {
        "ok": True,
        "action": "status",
        "scope_id": "sw-big",
        "status": "open",
        "huge_unused_blob": "x" * 12000,
    }
    capped = json.loads(t_scope._cap_scope_response_json(json.dumps(payload), action="status", scope_id="sw-big"))
    assert capped["truncated"] is True
    assert "huge_unused_blob" in (capped.get("dropped_keys") or []), capped


# ── [PSG-01/02] No phantom list/escalation/mojibake ──────────────────────────


def test_psg01_psg02_no_phantom_actions_or_mojibake(env):
    sid, _st = _open_squad(env)
    denied = json.loads(tools.hive_scope({"action": "suspend", "scope_id": sid}, session_id="c_lead"))
    assert denied["ok"] is False and denied["error_code"] == "unauthorized"
    assert "kind='need_decision'" in denied["error"], denied
    assert "kind='escalation'" not in denied["error"], denied
    assert "\u00e2\u20ac\u201d" not in denied["fix_example"], denied
    assert json.loads(denied["fix_example"])["kind"] == "need_decision"

    wp_src = (Path(__file__).resolve().parent.parent / "_runner" / "work_packet.py").read_text(encoding="utf-8")
    assert "hive_task(action='list')" not in wp_src
    assert "hive_task(action='dag')" in wp_src


# ── [SB-04 / Lock 5] Canonical role SSOT across schemas/packets/pv ───────────


def test_sb04_canonical_role_sets_locked():
    assert schemas._JUDGE_ROLE_NAMES == p_prof.JUDGE_ROLE_NAMES
    assert r_packets._JUDGE_ROLE_NAMES == p_prof.JUDGE_ROLE_NAMES
    assert r_pv._JUDGE_ROLE_NAMES == p_prof.JUDGE_ROLE_NAMES
    assert r_packets._COORDINATOR_ROLE_NAMES == p_prof.COORDINATOR_ROLE_NAMES
    assert r_pv._COORDINATOR_ROLE_NAMES == p_prof.COORDINATOR_ROLE_NAMES
    assert schemas._MANAGER_ROLE_NAMES == p_prof.MANAGER_ROLE_NAMES
    assert len(p_prof.HELPER_ROLE_NAMES) == len(set(p_prof.HELPER_ROLE_NAMES))


# ── [PSG-05/06] MICRO_SCOPE includes Sovereign Primary actions ───────────────


def test_psg05_micro_schemas_match_full_actions_within_cold_budget():
    full_scope = set(schemas.HIVE_SCOPE["parameters"]["properties"]["action"]["enum"])
    micro_scope = set(schemas.MICRO_SCOPE["parameters"]["properties"]["action"]["enum"])
    assert micro_scope == full_scope, sorted(full_scope - micro_scope)

    all_chars = len(json.dumps(schemas.ALL_SCHEMAS))
    assert all_chars <= 14_000, all_chars
    assert all_chars / 4.0 <= 4600
    assert len(json.dumps(schemas.LEAF_SCHEMAS)) / 4.0 <= 500


# ── [AC-04] Single coerce_bool helper ────────────────────────────────────────


def test_ac04_coerce_bool_canonical():
    assert p_cfg.coerce_bool("yes") is True
    assert p_cfg.coerce_bool("off", True) is False
    assert p_cfg.coerce_bool(1) is True
    assert p_cfg.coerce_bool(0, True) is False
    assert p_cfg.coerce_bool("unknown", True) is True
    assert p_cfg._coerce_bool is p_cfg.coerce_bool


# ── [AC-01] step_control cancel writes canonical status='cancelled' ──────────


def test_ac01_step_control_cancel_is_cancelled(env):
    sid, st_id = _open_squad(env)
    res = json.loads(
        tools.hive_scope({"action": "step_control", "scope_id": sid, "step_id": st_id, "op": "cancel"}, session_id="owner_w1c")
    )
    assert res["ok"] is True, res
    assert res["status"] == "cancelled", res
