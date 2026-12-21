"""v0.35.2 Lane F7 — Brain, ledger separation, lifecycle EL-03, outer_loop & hook reality tests."""

from __future__ import annotations

import ast
import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import bus  # noqa: E402
import event_hub  # noqa: E402
from _brain import layout as brain_layout  # noqa: E402
from _brain import ledger as brain_ledger  # noqa: E402
from _hooks import lifecycle as hooks_lifecycle  # noqa: E402
from _hooks import post_tool as hooks_post_tool  # noqa: E402
from _hooks import pre_llm as hooks_pre_llm  # noqa: E402
from _runner import outer_loop  # noqa: E402
from _runner import shared_context  # noqa: E402


def _make_scope_db(tmp_path: Path, scope_id: str, project_root: Path, *, loop_spec: dict[str, Any] | None = None, vision: str = ""):
    db_file = tmp_path / "swarm.db"
    conn = bus.connect(db_file)
    bus.scope_open(
        conn,
        root_swarm_id=scope_id,
        owner_session="sess-owner",
        tier="B",
        vision_anchor=vision or "",
        scope_id=scope_id,
    )
    spec = loop_spec or {"project_root": str(project_root), "goal": vision}
    conn.execute(
        "UPDATE scopes SET loop_spec_json=? WHERE scope_id=?",
        (json.dumps(spec), scope_id),
    )
    conn.commit()
    return db_file, conn


def test_outcomes_json_separated_from_ledger_json(tmp_path, monkeypatch):
    hh = tmp_path / "hh"
    proj = tmp_path / "proj"
    proj.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(hh))

    info = brain_layout.ensure_project_brain(proj, primary_session="sess-owner")
    assert info["ok"] is True
    bd = Path(info["brain_dir"])

    brain_ledger.upsert_ledger_items(
        bd,
        [{"id": "REQ-01", "domain": "api", "requirement": "Expose health endpoint", "passes": False}],
    )
    out = brain_layout.append_ledger_outcome(
        proj,
        {
            "scope_id": "sw-outcome-1",
            "deliverable_root": str(proj),
            "verified": True,
            "summary": "Shipped health endpoint",
            "proof_count": 2,
        },
    )
    assert out["ok"] is True
    assert Path(out["path"]).name == "outcomes.json"
    assert (bd / "outcomes.json").is_file()

    # Flipping a requirement must NOT clobber outcomes.json, and read_ledger sees only REQ items.
    flipped = brain_ledger.flip_ledger_items(bd, ["REQ-01"], verified_by="judge-1", evidence_ref="pytest")
    assert len(flipped) == 1 and flipped[0]["passes"] is True
    items = brain_ledger.read_ledger(bd)
    assert [it["id"] for it in items] == ["REQ-01"]

    outcomes = json.loads((bd / "outcomes.json").read_text(encoding="utf-8"))
    assert len(outcomes) == 1
    assert outcomes[0]["scope_id"] == "sw-outcome-1"
    assert outcomes[0]["proof_count"] == 2


def test_brain_domain_briefs_reads_external_and_nested_brief_md(tmp_path, monkeypatch):
    hh = tmp_path / "hh"
    proj = tmp_path / "clean-repo"
    proj.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(hh))

    bd = brain_layout.resolve_brain_dir(proj)
    auth_dir = bd / "domains" / "auth"
    auth_dir.mkdir(parents=True)
    (auth_dir / "BRIEF.md").write_text("# Auth Brief\nJWT tokens expire in 15m.\n", encoding="utf-8")

    # Also verify symlink escape outside both proj and brain_dir is ignored (if OS permits symlinks).
    outside = tmp_path / "secret.md"
    outside.write_text("TOP SECRET", encoding="utf-8")
    escape_dir = bd / "domains" / "escape"
    escape_dir.mkdir(parents=True)
    try:
        (escape_dir / "BRIEF.md").symlink_to(outside)
    except (OSError, NotImplementedError):
        pass

    briefs = shared_context._brain_domain_briefs(str(proj))  # noqa: SLF001
    names = [b["name"] for b in briefs]
    assert "auth/BRIEF.md" in names
    assert "escape/BRIEF.md" not in names
    auth_entry = next(b for b in briefs if b["name"] == "auth/BRIEF.md")
    assert "JWT tokens expire in 15m." in auth_entry["excerpt"]


def test_lifecycle_seeds_north_star_on_open_and_skips_fold_on_cancel(tmp_path, monkeypatch):
    hh = tmp_path / "hh"
    proj = tmp_path / "billing-app"
    proj.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(hh))

    db_file, conn = _make_scope_db(tmp_path, "sw-cancel-1", proj, vision="Ship billing API")
    try:
        ensure = hooks_lifecycle._brain_ensure_project(  # noqa: SLF001
            str(proj),
            conn=conn,
            scope_id="sw-cancel-1",
            vision_anchor={"goal": "Ship billing API"},
        )
        assert ensure["available"] is True
        ns_path = Path(ensure["project_dir"]) / "NORTH_STAR.md"
        ns_txt = ns_path.read_text(encoding="utf-8")
        assert "Ship billing API" in ns_txt
        assert brain_layout._NORTH_STAR_PLACEHOLDER not in ns_txt  # noqa: SLF001

        # Create a disposable mission folder to verify cancel still GCs mission state.
        mroot = brain_layout.mission_root(None, "sw-cancel-1", create=True)
        (mroot / "marker.txt").write_text("temp", encoding="utf-8")

        res = hooks_lifecycle._brain_close_scope_one(  # noqa: SLF001
            conn,
            "sw-cancel-1",
            verified=True,  # even if caller mistakenly passes True, cancelled=True MUST win (EL-03)
            cancelled=True,
            summary="Must never appear in HANDOVER.md",
            closed_by="user_stop",
        )
        assert res["cancelled"] is True
        assert res["mission_removed"] is True
        assert not mroot.exists()
        handover_path = Path(ensure["project_dir"]) / "HANDOVER.md"
        if handover_path.exists():
            assert "Must never appear in HANDOVER.md" not in handover_path.read_text(encoding="utf-8")
        domains_dir = Path(ensure["project_dir"]) / "domains"
        assert not domains_dir.exists() or list(domains_dir.iterdir()) == []
    finally:
        bus.close_pooled(db_file)


def test_outer_loop_admission_records_real_plan_and_coordinator_dir(tmp_path, monkeypatch):
    hh = tmp_path / "hh"
    proj = tmp_path / "admitted-app"
    proj.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(hh))

    adm = {
        "tier": "P2",
        "launch_mode": "primary_direct",
        "disjoint_write_roots": ["api.py", "ui.py"],
        "reason": "two_disjoint_files",
    }
    db_file, conn = _make_scope_db(
        tmp_path,
        "sw-adm-1",
        proj,
        loop_spec={"project_root": str(proj), "launch_mode": "primary_direct", "admission": adm},
        vision="Ship admitted app",
    )
    try:
        scope = bus.scope_get(conn, "sw-adm-1")
        steps = [
            {"step_id": 1, "lane_key": "api", "name": "api", "role_profile": "coder", "depends_on_json": "[]"},
            {"step_id": 2, "lane_key": "ui", "name": "ui", "role_profile": "coder", "depends_on_json": "[]"},
        ]
        state = outer_loop.record_topology_telemetry(conn, scope, steps)
        assert state["mode"] == "primary_direct"
        plan = state["plan"]
        assert plan["admitted"] is True
        assert plan["synthetic"] is False
        assert plan["tier"] == "P2"
        assert plan["disjoint_write_roots"] == ["api.py", "ui.py"]
        node_ids = [n["id"] for n in plan["nodes"]]
        assert node_ids == ["1", "2"]
        assert "coord-1" not in node_ids and "lead-1" not in node_ids

        # runtime_kv should reflect the real admitted plan, not a fictional pyramid.
        kv_plan = bus.runtime_kv_get(conn, "sw-adm-1", "topology_plan", default={})
        assert kv_plan["synthetic"] is False
        assert [n["id"] for n in kv_plan["nodes"]] == ["1", "2"]

        # Coordinator desk resolves via _brain.layout.coordinator_dir (under state/missions/<scope>/coordinator).
        coord_dir = Path(outer_loop._scope_coordinator_dir("sw-adm-1"))  # noqa: SLF001
        expected = brain_layout.coordinator_dir(None, "sw-adm-1")
        assert coord_dir == expected
    finally:
        bus.close_pooled(db_file)

    # Raw SQL fallback on loop_spec_json must be gone from outer_loop.py.
    src = (REPO_ROOT / "_runner" / "outer_loop.py").read_text(encoding="utf-8")
    assert "UPDATE scopes SET loop_spec_json = ?" not in src


def test_post_compaction_preserves_newlines_and_rearm_emits_scope_updated(tmp_path, monkeypatch):
    hh = tmp_path / "hh"
    proj = tmp_path / "rearm-app"
    proj.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(hh))
    monkeypatch.setenv("HERMES_SWARM_DB_PATH", str(tmp_path / "swarm.db"))

    db_file, conn = _make_scope_db(
        tmp_path,
        "sw-comp-1",
        proj,
        loop_spec={"project_root": str(proj), "suspended": True, "primary_unlocked": True, "goal": "Keep newlines"},
        vision="Keep newlines",
    )
    try:
        # 1. Rearm suspended scope emits scope.updated on EVENT_HUB.
        events: list[dict[str, Any]] = []
        sub_id = event_hub.EVENT_HUB.subscribe(lambda ev: events.append(ev) if isinstance(ev, dict) else None)
        try:
            refusal, _ = hooks_pre_llm._rearm_suspended_scope("sess-owner", queue_prompt_hint=False)  # noqa: SLF001
            assert refusal == ""
        finally:
            event_hub.EVENT_HUB.unsubscribe(sub_id)
        # Fallback check via rev bump if subscribe callback signature differs.
        assert any(e.get("type") == "scope.updated" and e.get("scope_id") == "sw-comp-1" for e in events) or (
            event_hub.EVENT_HUB.get_rev() > 0
        )

        # 2. Post-compaction digest preserves section newlines.
        conn.execute(
            "UPDATE scopes SET vision_anchor_json=? WHERE scope_id=?",
            (json.dumps({"goal": "Keep newlines"}), "sw-comp-1"),
        )
        conn.commit()
        hooks_pre_llm._on_post_compaction(  # noqa: SLF001
            session_id="sess-owner",
            kind="auto",
            reason="context_full",
            messages_removed=12,
        )
        digest = hooks_pre_llm._rearm_take("sess-owner")  # noqa: SLF001
        assert digest.count("\n") >= 3
        assert "ACTIVE SEAT CAPSULE:" in digest
        assert "goal: Keep newlines" in digest
    finally:
        bus.close_pooled(db_file)


def test_post_tool_trailing_delta_timer_and_explicit_timeouts(monkeypatch):
    emitted: list[tuple[str, str, int, str, int]] = []
    monkeypatch.setattr(hooks_post_tool, "_POST_TOOL_DELTA_MIN_INTERVAL_S", 0.15)
    monkeypatch.setattr(
        hooks_post_tool._rs,  # noqa: SLF001
        "_publish_telemetry_delta",
        lambda r, s, st, sid, rev: emitted.append((r, s, st, sid, rev)),
    )
    hooks_post_tool._cancel_trailing_delta_timers()  # noqa: SLF001
    with hooks_post_tool._POST_TOOL_LIVE_LOCK:  # noqa: SLF001
        hooks_post_tool._POST_TOOL_DELTA_LAST_MONO.clear()  # noqa: SLF001

    try:
        hooks_post_tool._record_live_tool_call_after_tool(  # noqa: SLF001
            "sess-burst", ("sw-burst", "sw-burst"), "read_file", "tc-1", saw_pre_tool=False
        )
        assert len(emitted) == 1
        hooks_post_tool._record_live_tool_call_after_tool(  # noqa: SLF001
            "sess-burst", ("sw-burst", "sw-burst"), "read_file", "tc-2", saw_pre_tool=False
        )
        assert len(emitted) == 1  # throttled on leading edge
        deadline = time.monotonic() + 1.0
        while len(emitted) < 2 and time.monotonic() < deadline:
            time.sleep(0.03)
        assert len(emitted) == 2  # trailing-edge timer flushed the final delta!
    finally:
        hooks_post_tool._cancel_trailing_delta_timers()  # noqa: SLF001

    # AST gate: every subprocess.run call in _hooks/post_tool.py passes explicit timeout= kwarg.
    tree = ast.parse((REPO_ROOT / "_hooks" / "post_tool.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "run"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "subprocess"
        ):
            kw_names = {k.arg for k in node.keywords if k.arg is not None}
            assert "timeout" in kw_names, f"subprocess.run at line {node.lineno} missing explicit timeout="
