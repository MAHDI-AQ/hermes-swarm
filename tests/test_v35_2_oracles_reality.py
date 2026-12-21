"""v0.35.2 Lane F4 — Oracles Reality Tests (hermetic, zero LLM, zero network).

Verifies:
1. ``_oracles.glue.step_plan`` & ``run_evidence`` forward ``task``, ``posture``,
   ``domain_pack``, ``doc_spec``, and real SQLite ``spans`` to ``_builtins.run_plan``
   so ``forensics.py`` and ``rubric_gen.py`` actually execute with real context.
2. ``_oracles.builtins.run_plan`` runs ``anti_slop`` in advisory mode by default
   on markdown/text deliverables (even when ``posture.source == 'auto'``), while
   still hard-failing when ``anti_slop=True``.
3. ``_oracles.rubric_gen.generate_rubric`` loads ``_spaces.voice_distiller.voice_rules``
   when ``voice.md`` exists under ``project_root``.
4. ``_oracles.glue.run_evidence`` logs a warning and surfaces ``record_error``
   when ``_record()`` raises instead of swallowing silently.
5. Every ``subprocess.run(...)`` call in ``_oracles/{runner,visual,paired_eval}.py``
   passes an explicit ``timeout=`` keyword argument.
"""

from __future__ import annotations

import ast
import json
import logging
from pathlib import Path
from typing import Any

import pytest

from _kit import load

REPO_ROOT = Path(__file__).resolve().parent.parent

bus = load("bus")
glue = load("_oracles.glue")
builtins = load("_oracles.builtins")
rubric_gen = load("_oracles.rubric_gen")
voice_distiller = load("_spaces.voice_distiller")


def _open_scope(tmp_path: Path, scope_id: str = "sw-f4", *, loop_spec: dict[str, Any] | None = None, domain_pack: str = ""):
    conn = bus.connect(str(tmp_path / "swarm.db"), pooled=False)
    spec = {"tier": "B", "project_root": str(tmp_path), "needs_coordinator": False, **(loop_spec or {})}
    bus.scope_open(
        conn,
        root_swarm_id=scope_id,
        scope_id=scope_id,
        owner_session="owner-f4",
        tier="B",
        vision_anchor={"goal": "Verify oracle wiring"},
        loop_spec=spec,
    )
    if domain_pack:
        conn.execute("UPDATE scopes SET domain_pack=? WHERE scope_id=?", (domain_pack, scope_id))
        conn.commit()
    return conn


def test_glue_forwards_context_and_spans_to_builtins_and_forensics_runs(tmp_path: Path) -> None:
    conn = _open_scope(tmp_path, loop_spec={"posture": "fact_source_check"}, domain_pack="research.brief")
    try:
        doc = tmp_path / "report.md"
        doc.write_text("# Summary\n\nMeasured throughput reached 142 req/s across 3 shards.\n", encoding="utf-8")
        step_id = bus.step_create(
            conn,
            "sw-f4",
            "writer",
            role_profile="coder",
            lane_key="writer",
            work_packet={
                "objective": "Write research report citing measured throughput numbers",
                "doc_spec": {"require_headings": ["Summary"]},
            },
        )
        # Seed a real evidence artifact containing the matching tool output span.
        bus.artifact_add(
            conn,
            "sw-f4",
            "sess-w",
            "bench-log",
            "evidence",
            "benchmark complete: throughput 142 req/s across 3 shards",
            meta={"command": "python bench.py", "returncode": 0, "valid": True, "auto_run": False},
            step_id=step_id,
            attempt=1,
        )
        step = bus.step_get(conn, "sw-f4", step_id)
        assert step is not None

        plan = glue.step_plan(conn, bus, "sw-f4", dict(step), files_changed=["report.md"], cwd=str(tmp_path), root=str(tmp_path))
        assert plan["oracle_type"] == "builtin"
        assert "research report" in plan["task"].lower()
        assert plan["posture_requested"] == "fact_source_check"
        assert plan["domain_pack"] == "research.brief"
        assert plan["doc_spec"] == {"require_headings": ["Summary"]}

        res = glue.run_evidence(
            conn,
            bus,
            "sw-f4",
            dict(step),
            cwd=str(tmp_path),
            producer_session="sess-w",
            attempt=1,
            files_changed=["report.md"],
            root=str(tmp_path),
        )
        checks = res.get("checks") or []
        f_checks = [c for c in checks if c.get("check") == "forensics"]
        assert f_checks, f"forensics check missing from {checks}"
        assert "no tool spans provided" not in f_checks[0]["detail"].lower()
    finally:
        conn.close()


def test_anti_slop_runs_advisory_by_default_and_hard_fails_when_enforced(tmp_path: Path) -> None:
    doc = tmp_path / "notes.md"
    doc.write_text("# Overview\n\nWe leverage robust synergy to transform the workflow.\n", encoding="utf-8")

    # Default auto posture -> anti_slop executes in advisory mode (never silently skipped).
    plan_default = builtins.build_plan(["notes.md"], str(tmp_path))
    res_adv = builtins.run_plan(plan_default, root=str(tmp_path))
    as_checks = [c for c in res_adv["checks"] if c["check"] == "anti_slop"]
    assert as_checks, f"anti_slop must run on markdown by default, got {res_adv['checks']}"
    assert as_checks[0]["ok"] is True
    assert "advisory:" in as_checks[0]["detail"].lower()

    # Explicitly enforced -> hard-fail on the same filler prose.
    plan_strict = {**plan_default, "anti_slop": True}
    res_strict = builtins.run_plan(plan_strict, root=str(tmp_path))
    as_strict = [c for c in res_strict["checks"] if c["check"] == "anti_slop"]
    assert as_strict and as_strict[0]["ok"] is False
    assert res_strict["ok"] is False


def test_rubric_gen_loads_voice_rules_when_voice_md_present(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes-home"))
    samples = [
        "Ship fast. Keep sentences short. Never hedge when a test proves it.",
        "Measure first, then cut. Name the exact file and line.",
        "Verify on real inputs before declaring done. Keep diffs minimal and crisp.",
    ]
    wr = voice_distiller.write_voice_rubric(tmp_path, samples=samples)
    assert wr["ok"] is True, wr

    rubric = rubric_gen.generate_rubric(
        "Draft release notes for v0.35.2",
        "dynamic_rubric",
        deliverable="RELEASE.md",
        project_root=str(tmp_path),
    )
    assert rubric["ok"] is True
    assert len(rubric["criteria"]) == 4
    v_rules = rubric.get("voice_rules") or []
    assert len(v_rules) >= 1
    c2 = next(c for c in rubric["criteria"] if c["id"] == "C2")
    assert v_rules[0] in c2["criterion"]


def test_glue_run_evidence_logs_and_surfaces_record_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    conn = _open_scope(tmp_path, scope_id="sw-f4err")
    try:
        doc = tmp_path / "app.py"
        doc.write_text("x = 1\n", encoding="utf-8")
        step_id = bus.step_create(conn, "sw-f4err", "coder", role_profile="coder", lane_key="coder")
        step = dict(bus.step_get(conn, "sw-f4err", step_id) or {})

        def _boom(*args: Any, **kwargs: Any) -> dict[str, Any]:
            raise RuntimeError("disk full simulated")

        monkeypatch.setattr(glue, "_record", _boom)
        with caplog.at_level(logging.WARNING):
            res = glue.run_evidence(
                conn, bus, "sw-f4err", step, cwd=str(tmp_path),
                producer_session="sess-c", attempt=1, files_changed=["app.py"], root=str(tmp_path),
            )
        assert res["artifact_id"] == 0
        assert "RuntimeError: disk full simulated" in res.get("record_error", "")
        assert any("disk full simulated" in rec.message for rec in caplog.records)
    finally:
        conn.close()


def test_oracles_subprocess_run_calls_pass_explicit_timeout_kwarg() -> None:
    for rel in ("_oracles/runner.py", "_oracles/visual.py", "_oracles/paired_eval.py"):
        src = (REPO_ROOT / rel).read_text(encoding="utf-8")
        tree = ast.parse(src, filename=rel)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if isinstance(func, ast.Attribute) and func.attr == "run" and isinstance(func.value, ast.Name) and func.value.id == "subprocess":
                kw_names = {kw.arg for kw in node.keywords if kw.arg}
                assert "timeout" in kw_names, f"{rel}:{node.lineno} subprocess.run missing explicit timeout= kwarg"
