"""v0.35.0 L3 — Verifier Gates, Evidence Diagnostics & Round-Verifier Dedupe.

Covers (hermetic, zero LLM, zero network, zero personal paths):
1. ``_bus.verification.obligation_falsification_gate`` ignores empty and
   negative-sentinel prose in singular ``verdict_data.falsifier`` on PASS while
   strictly blocking real falsifiers, ``obligation_falsifiers``, ``falsifiers``,
   ``failed_checks``, and failed ``checks`` entries.
2. ``_bus.verification.evidence_invalidate`` excludes transient temp/scratch
   paths (``probe-*``, ``/tmp/``, ``scratch/``) from invalidating valid
   project-tree evidence while still invalidating on real source edits and SHAs.
3. ``_bus.verification.gate_eval`` emits ``observed_commands`` and
   ``rejected_reasons`` (plus inline ``observed:`` summary) distinguishing
   ``stale_after_edit``, ``not_recognized_runner``, ``rc=N``, and
   ``tree_mismatch``.
4. ``_runner.outer_loop._baton_verifier_pairs`` recognizes live/pending
   explicit verifiers wired via ``depends_on_json`` (list or ``{"all": [...]}``),
   ignores ``blocked``/``failed``/``skipped``/``cancelled`` judge steps, and
   only credits ``done`` judge steps backed by a ``PASS`` verdict.
5. ``_runner.outer_loop._baton_dispatch_verifier`` names multi-builder round
   verifiers ``verify-round`` / ``verify-round-2``, sets ``round_verifier=True``,
   wires ``depends_on`` to all builders, preserves ``verify-<lane>`` for
   single-builder rounds, and skips auto-spawn when an explicit verifier
   already covers the round via ``depends_on_json``.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from _kit import load

bus = load("bus")
verification = load("_bus.verification")
outer_loop = load("_runner.outer_loop")


def _open_db(tmp_path: Path) -> sqlite3.Connection:
    conn = bus.connect(str(tmp_path / "swarm.db"), pooled=False)
    return conn


def _seed_scope(conn: sqlite3.Connection, scope_id: str = "sw-l3test", owner: str = "owner-1") -> dict[str, Any]:
    bus.scope_open(
        conn,
        root_swarm_id=scope_id,
        scope_id=scope_id,
        owner_session=owner,
        tier="B",
        vision_anchor={"goal": "Verify L3 invariants"},
        loop_spec={"tier": "B", "needs_coordinator": False, "chore_sweep": False},
    )
    return bus.scope_get(conn, scope_id) or {}


def test_obligation_falsification_gate_ignores_negative_sentinel_prose() -> None:
    benign_values = [
        "",
        "   ",
        "none",
        "NONE",
        "N/A",
        "n/a",
        "nil",
        "null",
        "nothing",
        "no falsifier",
        "no unresolved falsifiers",
        "all probed obligations held",
        "all obligations passed",
        "0 unresolved falsifiers",
        "none — every probed obligation held; closest edge: multi-ball kickback",
        "None: verified all checks independently",
    ]
    for val in benign_values:
        res = verification.obligation_falsification_gate({"falsifier": val})
        assert res["ok"] is True, f"sentinel {val!r} wrongly blocked PASS: {res}"
        assert res["falsifiers"] == []

    # Explicit negative sentinel in list form also cleared only for singular `falsifier`.
    res_l = verification.obligation_falsification_gate({"obligation_falsifiers": [], "falsifier": "none — all held"})
    assert res_l["ok"] is True


def test_obligation_falsification_gate_still_blocks_real_blockers() -> None:
    # Real failure prose in singular falsifier.
    for bad in (
        "OB-001 failed: ball tunneled through flipper at dt=1/60",
        "none of the tests passed after restart",
        "none worked under Windows headless",
        "missing handler for pause toggle",
    ):
        res = verification.obligation_falsification_gate({"falsifier": bad})
        assert res["ok"] is False, f"real failure {bad!r} must block PASS"
        assert bad in res["falsifiers"]

    # Structured blocker lists strictly fail even if singular falsifier says "none".
    assert verification.obligation_falsification_gate(
        {"obligation_falsifiers": ["OB-002 missing"], "falsifier": "none"}
    )["ok"] is False
    assert verification.obligation_falsification_gate(
        {"falsifiers": ["shader compile failed"], "falsifier": "none"}
    )["ok"] is False
    assert verification.obligation_falsification_gate(
        {"failed_checks": ["unit suite rc=1"], "falsifier": "none"}
    )["ok"] is False
    assert verification.obligation_falsification_gate(
        {"checks": [{"name": "e2e", "ok": False, "detail": "crash"}], "falsifier": "none"}
    )["ok"] is False


def test_evidence_invalidate_ignores_transient_probe_and_tmp_paths(tmp_path: Path) -> None:
    conn = _open_db(tmp_path)
    try:
        scope_id = "sw-l3inv"
        _seed_scope(conn, scope_id)
        step_id = bus.step_create(conn, scope_id, "render", role_profile="coder", lane_key="render")
        bus.evidence_record(conn, scope_id, step_id, 1, "sess-render", "node --test tests/", 0, "a" * 40)

        for transient in (
            "file:probe-1.mjs",
            "file:probe_check.py",
            "file:tmp-output.log",
            "/tmp/verify-scratch.js",
            "C:\\Temp\\probe-runner.mjs",
            "scratch/render/check.mjs",
            "__pycache__/mod.cpython-311.pyc",
        ):
            dropped = verification.evidence_invalidate(
                conn, scope_id, step_id, 1, transient, force=True, session_id="sess-render"
            )
            assert dropped == 0, f"transient path {transient!r} must not invalidate valid evidence"

        # Passing transient file via keyword arg is also ignored.
        assert verification.evidence_invalidate(
            conn, scope_id, step_id, 1, "file:probe-kw.js", force=True,
            session_id="sess-render", invalidating_file="probe-kw.js"
        ) == 0

        # Real source edit DOES invalidate.
        dropped_real = verification.evidence_invalidate(
            conn, scope_id, step_id, 1, "file:render.js", force=True, session_id="sess-render"
        )
        assert dropped_real == 1

        # Re-record and verify a real 40-hex tree SHA still invalidates.
        bus.evidence_record(conn, scope_id, step_id, 1, "sess-render", "node --test tests/", 0, "b" * 40)
        assert verification.evidence_invalidate(
            conn, scope_id, step_id, 1, "c" * 40, session_id="sess-render"
        ) == 1
    finally:
        conn.close()


def test_gate_eval_reports_observed_commands_with_exact_reasons(tmp_path: Path) -> None:
    conn = _open_db(tmp_path)
    try:
        scope_id = "sw-l3diag"
        _seed_scope(conn, scope_id)
        step_id = bus.step_create(conn, scope_id, "render", role_profile="coder", lane_key="render")

        # Record a real runner, invalidate it, then run a non-runner grep and a failing check.
        bus.evidence_record(conn, scope_id, step_id, 1, "sess-r", "node render.mock.test.mjs", 0, "1" * 40)
        verification.evidence_invalidate(conn, scope_id, step_id, 1, "file:render.js", force=True, session_id="sess-r")
        bus.evidence_record(conn, scope_id, step_id, 1, "sess-r", "grep -c drawBoss js/render.js", 0, "2" * 40)
        bus.evidence_record(conn, scope_id, step_id, 1, "sess-r", "node --test broken.test.mjs", 1, "2" * 40)

        gate = verification.gate_eval(conn, scope_id, step_id, expected_tree_sha_override="2" * 40)
        assert gate["ok"] is False
        assert gate["evidence_ok"] is False
        assert gate["runner_evidence_required"] is True

        obs = gate.get("observed_commands") or []
        reasons_by_cmd = {entry["command"]: entry["reason"] for entry in obs}
        assert reasons_by_cmd["node render.mock.test.mjs"] == "stale_after_edit"
        assert reasons_by_cmd["grep -c drawBoss js/render.js"] == "not_recognized_runner"
        assert reasons_by_cmd["node --test broken.test.mjs"] == "rc=1"
        assert "stale_after_edit" in gate["reason"]
        assert "not_recognized_runner" in gate["reason"]
        assert gate.get("rejected_reasons")
    finally:
        conn.close()


def test_baton_verifier_pairs_honors_depends_on_json_and_ignores_blocked(tmp_path: Path) -> None:
    conn = _open_db(tmp_path)
    try:
        scope_id = "sw-l3pairs"
        _seed_scope(conn, scope_id)
        b1 = bus.step_create(conn, scope_id, "physics", role_profile="coder", lane_key="physics")
        b2 = bus.step_create(conn, scope_id, "audio", role_profile="coder", lane_key="audio")
        builders = [
            {"step_id": b1, "attempt": 1, "lane_key": "physics", "status": "done"},
            {"step_id": b2, "attempt": 2, "lane_key": "audio", "status": "done"},
        ]

        # Blocked judge step must NOT suppress baton auto-verifier.
        v_blocked = bus.step_create(conn, scope_id, "qa-old", role_profile="verifier", lane_key="qa-old", depends_on=[b1, b2])
        conn.execute("UPDATE steps SET status='blocked' WHERE scope_id=? AND step_id=?", (scope_id, v_blocked))
        conn.commit()
        assert outer_loop._baton_verifier_pairs(conn, scope_id, builders=builders) == set()

        # Active explicit verifier wired solely via depends_on_json (list form) DOES cover both builders.
        v_live = bus.step_create(conn, scope_id, "qa-live", role_profile="verifier", lane_key="qa-live", depends_on=[b1, b2])
        conn.execute("UPDATE steps SET status='active' WHERE scope_id=? AND step_id=?", (scope_id, v_live))
        conn.commit()
        covered = outer_loop._baton_verifier_pairs(conn, scope_id, builders=builders)
        assert covered == {(b1, 1), (b2, 2)}

        # Dict form {"all": [...]} also works when pending.
        conn.execute("UPDATE steps SET status='pending', depends_on_json=? WHERE scope_id=? AND step_id=?",
                     (json.dumps({"all": [b1]}), scope_id, v_live))
        conn.commit()
        assert outer_loop._baton_verifier_pairs(conn, scope_id, builders=builders) == {(b1, 1)}

        # Done verifier without PASS verdict does NOT cover.
        conn.execute("UPDATE steps SET status='done' WHERE scope_id=? AND step_id=?", (scope_id, v_live))
        conn.commit()
        assert outer_loop._baton_verifier_pairs(conn, scope_id, builders=builders) == set()
    finally:
        conn.close()


def test_baton_dispatch_verifier_naming_collision_and_dedupe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    conn = _open_db(tmp_path)
    try:
        scope_id = "sw-l3round"
        scope = _seed_scope(conn, scope_id)
        b_audio = bus.step_create(conn, scope_id, "audio", role_profile="coder", lane_key="audio")
        b_phys = bus.step_create(conn, scope_id, "physics", role_profile="coder", lane_key="physics")
        builders = [
            {"step_id": b_audio, "name": "audio", "lane_key": "audio", "role_profile": "coder", "attempt": 1, "status": "done", "work_packet_json": "{}"},
            {"step_id": b_phys, "name": "physics", "lane_key": "physics", "role_profile": "coder", "attempt": 1, "status": "done", "work_packet_json": "{}"},
        ]

        spawned_steps: list[int] = []
        monkeypatch.setattr(outer_loop, "_baton_run_chore", lambda *a, **k: None)
        monkeypatch.setattr(outer_loop, "_precompute_verifier_bundle", lambda *a, **k: None)
        monkeypatch.setattr(outer_loop, "spawn_step", lambda ctx, c, sid, vsid: spawned_steps.append(vsid) or {"ok": True})

        # Multi-builder round -> named `verify-round` (NOT `verify-audio`), round_verifier=True, depends_on wired.
        res = outer_loop._baton_dispatch_verifier(None, conn, scope, scope_id, builders, builders)
        assert res is not None
        assert res["action"] == "baton_spawned_verifier"
        vsid = res["verifier_step_id"]
        vstep = bus.step_get(conn, scope_id, vsid)
        assert vstep is not None
        assert vstep["name"] == "verify-round"
        assert vstep["lane_key"] == "verify-round"
        vpkt = json.loads(vstep["work_packet_json"] or "{}")
        assert vpkt["round_verifier"] is True
        vdeps = json.loads(vstep["depends_on_json"] or "[]")
        assert sorted(vdeps) == sorted([b_audio, b_phys])

        # Second dispatch while `verify-round` is still pending is skipped (zero duplicate auto-verifier).
        res_dup = outer_loop._baton_dispatch_verifier(None, conn, scope, scope_id, builders, builders)
        assert res_dup is None

        # Mark first round verifier skipped and add a new builder -> collision-safe `verify-round-2`.
        conn.execute("UPDATE steps SET status='skipped' WHERE scope_id=? AND step_id=?", (scope_id, vsid))
        conn.commit()
        steps_with_prev = [*builders, dict(vstep)]
        res2 = outer_loop._baton_dispatch_verifier(None, conn, scope, scope_id, steps_with_prev, builders)
        assert res2 is not None
        vstep2 = bus.step_get(conn, scope_id, res2["verifier_step_id"])
        assert vstep2 is not None
        assert vstep2["name"] == "verify-round-2"

        # Single-builder round still gets `verify-<lane>` and round_verifier=False.
        single_scope = "sw-l3single"
        s_scope = _seed_scope(conn, single_scope)
        sb = bus.step_create(conn, single_scope, "audio", role_profile="coder", lane_key="audio")
        s_builders = [{"step_id": sb, "name": "audio", "lane_key": "audio", "role_profile": "coder", "attempt": 1, "status": "done", "work_packet_json": "{}"}]
        res_s = outer_loop._baton_dispatch_verifier(None, conn, s_scope, single_scope, s_builders, s_builders)
        assert res_s is not None
        sv = bus.step_get(conn, single_scope, res_s["verifier_step_id"])
        assert sv is not None
        assert sv["name"] == "verify-audio"
        assert json.loads(sv["work_packet_json"] or "{}")["round_verifier"] is False
    finally:
        conn.close()


def test_baton_dispatch_skips_when_explicit_verifier_depends_on_round(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    conn = _open_db(tmp_path)
    try:
        scope_id = "sw-l3explicit"
        scope = _seed_scope(conn, scope_id)
        b1 = bus.step_create(conn, scope_id, "api", role_profile="coder", lane_key="api")
        b2 = bus.step_create(conn, scope_id, "cli", role_profile="coder", lane_key="cli")
        bus.step_create(conn, scope_id, "qa-manual", role_profile="verifier", lane_key="qa-manual", depends_on=[b1, b2])
        builders = [
            {"step_id": b1, "name": "api", "lane_key": "api", "role_profile": "coder", "attempt": 1, "status": "done", "work_packet_json": "{}"},
            {"step_id": b2, "name": "cli", "lane_key": "cli", "role_profile": "coder", "attempt": 1, "status": "done", "work_packet_json": "{}"},
        ]
        monkeypatch.setattr(outer_loop, "spawn_step", lambda *a, **k: pytest.fail("must not spawn duplicate verifier"))
        assert outer_loop._baton_dispatch_verifier(None, conn, scope, scope_id, builders, builders) is None
    finally:
        conn.close()
