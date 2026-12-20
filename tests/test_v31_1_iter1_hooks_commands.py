"""Iteration 1D Lane 2 (``lane-hooks-commands``) regression suite.

Verifies every P0/P1/P2 fix across ``plugin.yaml``, ``__init__.py``, ``commands.py``,
and ``_hooks/*.py`` hermetically (zero network/LLM calls).
"""

from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import __init__ as plugin_init  # noqa: E402
import bus  # noqa: E402
import commands  # noqa: E402
import runtime_state as rs  # noqa: E402
from _hooks import config as hooks_config  # noqa: E402
from _hooks import lifecycle as hooks_lifecycle  # noqa: E402
from _hooks import live_wiring  # noqa: E402
from _hooks import opt_in as hooks_opt_in  # noqa: E402
from _hooks import pre_tool as hooks_pre_tool  # noqa: E402
from _hooks import session_maps as hooks_session_maps  # noqa: E402
from _hooks import telemetry_store  # noqa: E402


def test_plugin_yaml_declares_only_active_capabilities_and_i18n_rpc():
    manifest = yaml.safe_load((REPO_ROOT / "plugin.yaml").read_text(encoding="utf-8"))
    caps = set(manifest.get("capabilities") or [])
    assert caps == {"conversation.cards"}
    assert "llm.side_question" not in caps
    assert "llm.session_fork" not in caps
    assert "gateway.platform_actions" not in caps

    surfaces = plugin_init._rpc_surfaces()
    assert surfaces["ok"] is True
    assert "en" in surfaces["locales"]
    assert "ar" in surfaces["locales"]


def test_apply_config_reads_rsi_and_ui_placement(monkeypatch):
    vals = {
        "ui_placement": "composer",
        "rsi_mode": "active",
        "rsi_max_budget_share": 0.08,
    }
    ctx = SimpleNamespace(get_config=lambda key, default=None: vals.get(key, default))
    hooks_config._apply_config(ctx)
    cfg = rs.get_runtime_config()
    assert cfg["ui_placement"] == "composer"
    assert cfg["rsi_mode"] == "active"
    assert cfg["rsi_max_budget_share"] == pytest.approx(0.08)
    # Restore clean defaults.
    default_ctx = SimpleNamespace(get_config=lambda key, default=None: default)
    hooks_config._apply_config(default_ctx)


def test_steward_post_close_dispatch_v108_idle_task_and_thread_fallback(tmp_path):
    project = tmp_path / "proj"
    project.mkdir()
    db_path = str(tmp_path / "bus.db")
    conn = bus.connect(db_path)
    try:
        # 1. Hermes v1.0.8 keyword-only interval_hours signature accepted.
        seen: list[tuple[str, float]] = []

        class _V108Ctx:
            def get_config(self, key, default=None):
                return "shadow" if key == "rsi_mode" else default

            def register_idle_task(self, name, handler, *, interval_hours):
                seen.append((name, interval_hours))

        res_v108 = live_wiring.steward_post_close_dispatch(
            conn, {"owner_session": "s1"}, "sc_v108", str(project), ctx=_V108Ctx()
        )
        assert res_v108["ok"] is True
        assert res_v108["scheduled"] == "idle_task"
        assert seen and seen[0][0] == "hermes-swarm-stewards"
        assert seen[0][1] == pytest.approx(1.0)

        # 2. If register_idle_task raises TypeError, fall back to daemon thread cleanly.
        live_wiring._STEWARD_IDLE_REGISTERED = False
        class _BrokenCtx:
            def get_config(self, key, default=None):
                return "off" if key == "rsi_mode" else default

            def register_idle_task(self, *args, **kwargs):
                raise TypeError("unexpected signature")

        res_fb = live_wiring.steward_post_close_dispatch(
            conn, {"owner_session": "s1"}, "sc_fb", str(project), ctx=_BrokenCtx()
        )
        assert res_fb["ok"] is True
        assert res_fb["scheduled"] == "thread"
        assert isinstance(res_fb.get("thread"), threading.Thread)
        res_fb["thread"].join(timeout=5.0)
    finally:
        bus.close_pooled(db_path)


def test_deliver_to_session_uses_inject_message_not_emit_to_session():
    called: list[str] = []

    class _Ctx:
        def emit_to_session(self, *args, **kwargs):
            called.append("emit")
            return True

        def inject_message(self, body, *, session_key=None):
            called.append(f"inject:{session_key}:{body}")
            return True

    res = hooks_session_maps._deliver_to_session(_Ctx(), "sid_123", "Launch @coordinator now")
    assert res["ok"] is True
    assert res["mode"] == "inject_message"
    assert "emit" not in called
    assert any(c.startswith("inject:") and "Launch @coordinator now" in c for c in called)


def test_on_session_delete_handles_bulk_deleted_ids(monkeypatch):
    forgotten: list[str] = []
    monkeypatch.setattr(
        hooks_session_maps, "_forget_session_bindings", lambda sid, conversation_id="": forgotten.append(sid)
    )
    hooks_session_maps._on_session_delete(session_id="primary", deleted_ids=["primary", "child_a", "child_b"])
    assert forgotten == ["primary", "child_a", "child_b"]


def test_opt_in_control_verbs_never_arm_primary():
    for cmd in (
        "/swarm pause",
        "/swarm cancel",
        "/swarm kill",
        "/swarm undo",
        "/swarm history",
        "/swarm packs",
        "/swarm pack export",
        "/swarm hygiene",
    ):
        assert hooks_opt_in._is_slash_or_skill_opt_in_message(cmd) is False, cmd
        hard_out, status_only = hooks_opt_in._classify_opt_out_message(cmd)
        assert status_only is True, cmd
        if cmd in ("/swarm cancel", "/swarm kill"):
            assert hard_out is True, cmd


def test_stop_pause_resume_semantics_and_packs_alias(monkeypatch):
    calls: list[dict] = []

    def _fake_dispatch(ctx, payload, session):
        calls.append(dict(payload))
        if payload.get("action") == "cancel":
            return {"ok": True, "scope_id": "sc_stop", "state": "cancelled"}
        if payload.get("action") == "suspend":
            return {"ok": False, "error": "cannot suspend"}
        if payload.get("action") == "resume":
            return {"ok": False, "error": "no active paused swarm"}
        return {"ok": True}

    monkeypatch.setattr(commands, "_dispatch_scope", _fake_dispatch)
    rs._session_coords_set("sess_ctrl", "sc_stop", "sc_stop")
    stop_out = commands._stop_swarm(None, "sess_ctrl")
    assert calls[0]["action"] == "cancel"
    assert "no merge" in stop_out.lower() or "cancelled" in stop_out.lower()
    assert rs._session_coords_get("sess_ctrl") is None

    # Failed pause / resume must not falsely flip opt-in/out before verifying response.
    pause_err = commands._pause_swarm(None, "sess_pause_fail")
    assert "could not pause" in pause_err.lower()
    assert not rs._is_opted_out_ram("sess_pause_fail")

    resume_err = commands._resume_swarm(None, "sess_resume_fail")
    assert "no paused swarm" in resume_err.lower()
    assert not rs._is_opted_in_ram("sess_resume_fail")

    assert commands._spaces_direct_rest("packs export") == ("pack", "export")
    assert commands._spaces_direct_rest("pack export") == ("pack", "export")


def test_brain_fold_never_defaults_cancelled_or_missing_verified_to_true(monkeypatch):
    seen: list[dict] = []
    monkeypatch.setattr(
        hooks_lifecycle,
        "brain_on_scope_close",
        lambda conn, scope_id, result=None, summary="": seen.append({"scope_id": scope_id, "result": dict(result or {})}),
    )
    monkeypatch.setattr(hooks_lifecycle, "_brain_fold_member_lease", lambda *a, **kw: None)

    # Cancelled scope -> never folds brain_on_scope_close.
    hooks_lifecycle._brain_fold_member_on_stop(
        None,
        {"state": "cancelled", "closed_ts": time.time()},
        "sc_c",
        "canon_c",
        {"step_id": 1, "status": "cancelled"},
        "coder",
        "cancel",
        True,
        False,
        "stopped",
        "cancelled",
    )
    assert seen == []

    # Closed scope lacking `verified` column -> defaults to False, NOT True!
    hooks_lifecycle._brain_fold_member_on_stop(
        None,
        {"state": "closed", "closed_ts": time.time()},
        "sc_u",
        "canon_u",
        {"step_id": 1, "status": "done"},
        "coder",
        None,
        True,
        False,
        "done",
        "completed",
    )
    assert len(seen) == 1
    assert seen[0]["result"]["verified"] is False


def test_judge_report_write_eligible_allows_probe_scripts_and_relative_paths(tmp_path):
    proj = tmp_path / "repo"
    proj.mkdir()
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    base_ctx = {
        "is_verifier": True,
        "is_readonly_judge": True,
        "is_spec_test_author": False,
        "allow_scratch_write": True,
        "project_root": str(proj),
        "scratch_dir": str(scratch),
        "own_scratch_dirs": [str(scratch)],
    }
    assert hooks_pre_tool._judge_report_write_eligible("write_file", {"path": "REPORT.md", "content": "ok"}, base_ctx) is True
    assert hooks_pre_tool._judge_report_write_eligible("write_file", {"path": "verification/verify.js", "content": "ok"}, base_ctx) is True
    assert hooks_pre_tool._judge_report_write_eligible("write_file", {"path": str(scratch / "verify.py"), "content": "ok"}, base_ctx) is True
    assert hooks_pre_tool._judge_report_write_eligible("write_file", {"path": str(proj / "src" / "app.py"), "content": "no"}, base_ctx) is False
    assert hooks_pre_tool._judge_report_write_eligible("write_file", {"path": "src/app.py", "content": "no"}, base_ctx) is False
    assert hooks_pre_tool._judge_report_write_eligible("write_file", {"path": "../escape.md", "content": "no"}, base_ctx) is False
    assert hooks_pre_tool._judge_report_write_eligible("write_file", {"path": "C:evil.js", "content": "no"}, base_ctx) is False
    assert hooks_pre_tool._judge_report_write_eligible("write_file", {"path": "report.md:ads", "content": "no"}, base_ctx) is False
    assert hooks_pre_tool._judge_report_write_eligible("write_file", {"path": "package.json", "content": "no"}, base_ctx) is False
    assert hooks_pre_tool._judge_report_write_eligible("write_file", {"path": "REPORT.md", "content": "no"}, {**base_ctx, "allow_scratch_write": False}) is False


def test_telemetry_target_reuses_existing_step_bucket_and_session_coords_pop():
    rs._session_coords_set("tel_sid", "root_t", "scope_t")
    with rs.LIVE_TELEMETRY_LOCK:
        rs.LIVE_TELEMETRY[("scope_t", 7, "tel_sid")] = {"input_tokens": 100}
    try:
        r_id, sc_id, step_id, canon = telemetry_store._resolve_telemetry_target("tel_sid")
        assert (r_id, sc_id, step_id, canon) == ("root_t", "scope_t", 7, "tel_sid")
        rs._session_coords_pop("tel_sid")
        assert rs._session_coords_get("tel_sid") is None
    finally:
        with rs.LIVE_TELEMETRY_LOCK:
            rs.LIVE_TELEMETRY.pop(("scope_t", 7, "tel_sid"), None)
        rs._session_coords_pop("tel_sid")


def test_swarm_launch_rejects_emit_to_session_only_host():
    emit_only_ctx = SimpleNamespace(emit_to_session=lambda *a, **kw: True)
    msg = commands._launch_swarm(emit_only_ctx, "build a game", inject_key="sess_emit_only", owner_id="sess_emit_only")
    assert "cannot start a swarm from a command" in msg.lower()
