"""Iteration 8B-C (v0.33.0) tests: tools, schemas, policies, and zero silent clamps."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Any

import pytest

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
if str(_ROOT / "tests") not in sys.path:
    sys.path.insert(0, str(_ROOT / "tests"))

from _kit import load

bus = load("bus")
tools = load("tools")
schemas = load("schemas")
loop_driver = load("loop_driver")
p_cfg = load("_policies.config")
p_prof = load("_policies.profiles")
t_scope = load("_tools.scope")
t_submit = load("_tools.submit")
t_msg = load("_tools.messaging")
t_common = load("_tools.common")


class _Ctx:
    def __init__(self, cwd: Path):
        self._cwd = str(cwd)
        self.config: dict[str, Any] = {}

    def get_config(self, key: str, default: Any = None) -> Any:
        return self.config.get(key, default)

    def session_cwd(self) -> str:
        return self._cwd

    def dispatch_tool(self, name: str, args: Any = None, *, session_id: str = "") -> str:
        return json.dumps({"ok": True, "subagent_id": "sa-test-1"})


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
    sid = "sw-iter8-c"
    bus.scope_open(
        conn,
        root_swarm_id=sid,
        owner_session="owner_p",
        vision_anchor={"goal": "Verify iter 8B-C contracts"},
        loop_spec={"project_root": str(env["proj"]), "cwd": str(env["proj"])},
    )
    bus.roster_upsert(conn, sid, "c_lead", role_name="coordinator", role_profile="coordinator", parent_session="owner_p", state="waiting")
    bus.roster_upsert(conn, sid, "w_coder", role_name="coder", role_profile="coder", parent_session="c_lead", state="active")
    st = bus.step_create(conn, sid, "implement-core", role_profile="coder", lane_key="implement-core", work_packet={"allowed_paths": ["src/engine/"]})
    conn.execute("UPDATE steps SET child_session='w_coder', status='active' WHERE scope_id=? AND step_id=?", (sid, int(st)))
    conn.commit()
    return sid, int(st)


# ── [CLAMP-01/CHAOS8-03] hive_inbox honors max_chars up to 64,000 ────────────


def test_hive_inbox_honors_max_chars_12000_and_reports_clamped(env):
    sid, _st = _open_squad(env)
    conn = env["conn"]
    long_report = "VERIFICATION REPORT: " + ("Playwright E2E check detail line. " * 260)
    assert len(long_report) > 8500
    bus.post_msg(
        conn,
        sid,
        "w_coder",
        "coder",
        "info",
        long_report,
        to_session="owner_p",
        channel="main",
    )
    conn.commit()

    # compact=False, max_chars=12000 must NOT squash to 3000 or clip body to 600 chars!
    # (Pyramid routing directs worker info messages to @coordinator 'c_lead'.)
    res = json.loads(
        tools.hive_inbox({"scope_id": sid, "since_seq": 0, "compact": False, "max_chars": 12000, "advance": False}, session_id="c_lead")
    )
    assert res["ok"] is True, res
    assert res["max_chars"] == 12000
    assert res.get("clamped") is not True
    assert len(res["messages"]) == 1, res
    assert long_report[:8000] in res["messages"][0]["body"]

    # Requesting above 64,000 sets explicit clamped + clamped_from metadata.
    res_hi = json.loads(
        tools.hive_inbox({"scope_id": sid, "since_seq": 0, "compact": False, "max_chars": 150000, "advance": False}, session_id="c_lead")
    )
    assert res_hi["ok"] is True
    assert res_hi["max_chars"] == 64000
    assert res_hi["clamped"] is True
    assert res_hi["clamped_from"] == 150000


# ── [SD-SELF] suspend owner-only & coordinator read-only inspect ─────────────


def test_hive_scope_suspend_owner_only_and_inspect_coord_allowed(env):
    sid, _st = _open_squad(env)

    # @coordinator must NOT be able to self-suspend the swarm!
    denied_susp = json.loads(
        tools.hive_scope({"action": "suspend", "scope_id": sid, "reason": "stuck"}, session_id="c_lead")
    )
    assert denied_susp["ok"] is False and denied_susp["error_code"] == "unauthorized", denied_susp
    assert "need_decision" in denied_susp["error"].lower()

    # Owner CAN suspend and gets pause_summary back.
    ok_susp = json.loads(
        tools.hive_scope({"action": "suspend", "scope_id": sid, "reason": "manual review"}, session_id="owner_p")
    )
    assert ok_susp["ok"] is True and ok_susp["suspended"] is True
    assert isinstance(ok_susp.get("pause_summary"), dict)
    assert "kind" in ok_susp["pause_summary"]

    # @coordinator IS allowed read-only inspect (with runtime_limits + pause_summary + budget_summary).
    insp_coord = json.loads(tools.hive_scope({"action": "inspect", "scope_id": sid}, session_id="c_lead"))
    assert insp_coord["ok"] is True, insp_coord
    assert isinstance(insp_coord.get("runtime_limits"), dict)
    assert isinstance(insp_coord.get("pause_summary"), dict)
    assert isinstance(insp_coord.get("budget_summary"), dict)
    assert insp_coord["runtime_limits"].get("verifier_green_max_tool_calls") == 0
    assert insp_coord["runtime_limits"].get("max_step_turns") == 0

    # Worker is still denied inspect (EL-02).
    insp_w = json.loads(tools.hive_scope({"action": "inspect", "scope_id": sid}, session_id="w_coder"))
    assert insp_w["ok"] is False and insp_w["error_code"] == "unauthorized"


# ── [GEN8-01] same-owner self-heal & stale_owner args_sha256 ─────────────────


def test_submit_same_owner_generation_self_heals_and_stale_audit_has_sha256(env, monkeypatch: pytest.MonkeyPatch):
    sid, st_id = _open_squad(env)
    conn = env["conn"]
    # Stamp step with generation 1.
    loop_driver._update_step_packet(conn, sid, st_id, {"owner_run_token": 1})
    step = loop_driver._step_fetch(conn, sid, st_id)

    # Same active owner arriving with HIGHER run token (8 > 1) self-heals instead of stale_owner!
    monkeypatch.setattr(loop_driver, "current_run_token", lambda: 8)
    t_submit._assert_owner_generation(
        step, scope_id=sid, canon_caller="w_coder", raw_session="w_coder", conn=conn
    )
    healed = loop_driver._step_fetch(conn, sid, st_id)
    healed_pkt = json.loads(healed["work_packet_json"])
    assert healed_pkt["owner_run_token"] == 8

    # Genuinely older run token (2 < 8) is still rejected AND _audit_stale_owner populates args_sha256.
    monkeypatch.setattr(loop_driver, "current_run_token", lambda: 2)
    with pytest.raises(t_submit._StaleOwner) as exc_info:
        t_submit._assert_owner_generation(
            healed, scope_id=sid, canon_caller="w_coder", raw_session="w_coder", conn=conn
        )
    sub_args = {"outcome": "done", "step_id": st_id, "summary": "late retry submit"}
    expected_sha = hashlib.sha256(
        json.dumps(sub_args, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
    ).hexdigest()
    t_submit._audit_stale_owner(conn, sid, st_id, "w_coder", exc_info.value, args=sub_args)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(audit_chain)").fetchall()}
    if "args_sha256" in cols:
        row = conn.execute(
            "SELECT args_sha256 FROM audit_chain WHERE scope_id=? AND event_type='submit_stale_owner' ORDER BY rowid DESC LIMIT 1",
            (sid,),
        ).fetchone()
        assert row is not None and row[0] == expected_sha


# ── Stub blocked rejection & tiny artifact.md coalescing ─────────────────────


def test_submit_rejects_stub_blocked_and_coalesces_tiny_artifact_spam(env):
    sid, st_id = _open_squad(env)
    for stub in ("placeholder", "wip", "TBD", "too short"):
        res = json.loads(
            tools.hive_submit(
                {"scope_id": sid, "step_id": st_id, "outcome": "blocked", "summary": stub},
                session_id="w_coder",
            )
        )
        assert res["ok"] is False and res["error_code"] == "invalid_param", (stub, res)
        assert "placeholder" in res["error"].lower() or "stub" in res["error"].lower()

    # Coalesce 5 tiny inline artifact.md fragments into 1 single item.
    items = t_submit._inline_artifact_items([f"tiny fragment #{i}" for i in range(5)])
    assert len(items) == 1
    assert items[0]["name"] == "artifact.md"
    assert "tiny fragment #0" in items[0]["text"] and "tiny fragment #4" in items[0]["text"]


# ── Evidence observed_commands & falsifier echo ──────────────────────────────


def test_submit_evidence_echoes_observed_commands_and_falsifiers(env):
    sid, st_id = _open_squad(env)
    conn = env["conn"]
    step = loop_driver._step_fetch(conn, sid, st_id)
    fail_json = json.loads(
        t_submit._format_evidence_gate_fail(
            conn,
            sid,
            step,
            st_id,
            "w_coder",
            1,
            {
                "reason": "no recognized test/build runner",
                "runner_evidence_required": True,
                "observed_commands": ["rm -rf tmp && node --test"],
                "rejected_reasons": ["prefix rm flagged non-evidence"],
            },
        )
    )
    assert fail_json["error_code"] == "evidence_not_verification"
    assert fail_json["observed_commands"] == ["rm -rf tmp && node --test"]
    assert fail_json["rejected_reasons"] == ["prefix rm flagged non-evidence"]

    # Fix examples for iter8 codes are non-empty concrete JSON.
    for code in ("evidence_not_verification", "obligation_falsification_gate", "invalid_kind"):
        ex = t_common._fix_example_for("", code, {})
        assert ex and isinstance(json.loads(ex), dict), code


# ── [VER-REDESIGN-05] review_paths schema & auto-inheritance ─────────────────


def test_spawn_review_paths_schema_and_cold_chat_budget(env):
    assert "review_paths" in schemas.HIVE_SPAWN["parameters"]["properties"]
    assert "review_paths" in schemas._WORKER_ITEM_PROPS
    all_chars = len(json.dumps(schemas.ALL_SCHEMAS))
    leaf_tok = len(json.dumps(schemas.LEAF_SCHEMAS)) / 4.0
    assert all_chars <= 14_000, f"ALL_SCHEMAS too large: {all_chars}"
    assert all_chars / 4.0 <= 4600
    assert leaf_tok <= 500

    sid, st_id = _open_squad(env)
    res = json.loads(
        tools.hive_spawn(
            {
                "scope_id": sid,
                "name": "qa_check",
                "role": "verifier",
                "brief": "Verify src/engine/ thoroughly.",
                "depends_on": [st_id],
            },
            session_id="c_lead",
        )
    )
    assert res["ok"] is True, res
    v_step = loop_driver._step_fetch(env["conn"], sid, int(res["step_id"]))
    v_pkt = json.loads(v_step["work_packet_json"])
    assert "src/engine/" in (v_pkt.get("review_paths") or []), v_pkt


# ── [CLAMP-04] _SCOPE_KEEP_KEYS retains pause & budget summaries ─────────────


def test_scope_keep_keys_preserve_pause_and_budget_summaries():
    big_payload = {
        "ok": True,
        "action": "inspect",
        "scope_id": "sw-big",
        "pause_summary": {"kind": "paused_system", "reason": "watchdog nudge exhausted"},
        "pause_reason": "watchdog nudge exhausted",
        "stop_reason": "probe budget",
        "stopped_steps": [{"step_id": 4, "name": "qa-verify", "reason": "6/6"}],
        "budget_summary": {"unlimited": True, "usage": {"tokens": 78400000, "cache_read_tokens": 76300000}},
        "runtime_limits": {"verifier_green_max_tool_calls": 0},
        "filler": "x" * 10000,
    }
    capped = json.loads(
        t_scope._cap_scope_response_json(json.dumps(big_payload), action="inspect", scope_id="sw-big")
    )
    assert capped["truncated"] is True
    for k in ("pause_summary", "pause_reason", "stop_reason", "stopped_steps", "budget_summary", "runtime_limits"):
        assert k in capped, k


# ── Contract 3 defaults & profiles effective_max_tokens ──────────────────────


def test_contract3_config_defaults_and_profiles_effective_max_tokens():
    for key in (
        "verifier_green_max_tool_calls",
        "verifier_red_max_tool_calls",
        "maker_soft_tool_call_reminder",
        "maker_hard_max_tool_calls",
        "max_step_turns",
    ):
        assert p_cfg.CONFIG_DEFAULTS[key] == 0, (key, p_cfg.CONFIG_DEFAULTS[key])
    assert p_prof.RUNAWAY_LIMIT_DEFAULTS["max_step_turns"] == 0
    assert p_prof.apply_turn_budget(250, {}) == 250
    assert p_prof.effective_max_tokens("local", "qwen", {"child_response_max_tokens": 4096, "max_tokens_default": 9999}) == 4096
    assert p_prof.effective_max_tokens("local", "qwen", {"max_tokens_default": 2048}) == 2048
    assert p_prof.effective_max_tokens("openai", "gpt-5", {"child_response_max_tokens": 4096}) == 0
