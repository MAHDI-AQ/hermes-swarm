"""Iteration 7B Lane 7B-D1 tests: ORA-01/04/05/06/09/10/12, GP7-01/05/06/13, AUD7-09."""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from _kit import load as _kit_load

preflight = _kit_load("_oracles.preflight")
glue = _kit_load("_oracles.glue")
builtins = _kit_load("_oracles.builtins")
forensics = _kit_load("_oracles.forensics")
doc_auditor = _kit_load("_oracles.doc_file_auditor")
obligation_auditor = _kit_load("_oracles.obligation_auditor")
iac_guard = _kit_load("_devops.iac_guard")
bus = _kit_load("bus")


# ── ORA-01 / GP7-01 / GP7-05 / GP7-13: _oracles/preflight.py ─────────────────


def test_ora01_preflight_refuses_cwd_fallback_when_root_empty(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_daemon = tmp_path / "daemon-repo"
    (fake_daemon / ".git").mkdir(parents=True)
    (fake_daemon / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    monkeypatch.chdir(fake_daemon)

    manifest = preflight.run_preflight("")
    assert manifest["project_root"] == ""
    assert manifest["has_git"] is False
    assert manifest["has_python_project"] is False
    assert manifest["commands"] == []
    assert manifest["reason"] == "no_project_root"


def test_gp701_manifest_fresh_rejects_empty_root_and_shortens_capped_ttl(tmp_path: Path) -> None:
    repo = tmp_path / "proj"
    repo.mkdir()
    now = time.time()
    entry = {"schema": 1, "checked_ts": now, "project_root": str(repo), "capped": False}
    assert preflight.manifest_fresh(entry, "") is False
    assert preflight.manifest_fresh(entry, str(repo), now=now + 10.0) is True

    capped_entry = {**entry, "capped": True}
    assert preflight.manifest_fresh(capped_entry, str(repo), ttl_s=900.0, now=now + 10.0) is True
    assert preflight.manifest_fresh(capped_entry, str(repo), ttl_s=900.0, now=now + 45.0) is False


def test_gp705_preflight_default_2000ms_and_zero_means_uncapped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = tmp_path / "proj"
    repo.mkdir()
    assert preflight.CAP_S == 2.0
    m_default = preflight.run_preflight(str(repo))
    assert m_default["cap_ms"] == 2000

    monkeypatch.setenv("HERMES_SWARM_PREFLIGHT_CAP_MS", "0")
    m_uncapped = preflight.run_preflight(str(repo))
    assert m_uncapped["cap_ms"] == 0
    assert m_uncapped["capped"] is False


def test_gp713_render_lines_reports_omitted_count() -> None:
    manifest = {"commands": [f"cmd-{i}" for i in range(10)]}
    lines = preflight.render_lines(manifest, limit=8)
    assert len(lines) == 10  # heading + 8 cmds + (+2 more)
    assert "(+2 more)" in lines[-1]


# ── ORA-01 / ORA-04 / ORA-05 / ORA-12 / GP7-06: _oracles/glue.py ─────────────


def test_ora01_scope_manifest_skips_probe_when_root_empty(tmp_path: Path) -> None:
    conn = bus.connect(str(tmp_path / "bus.db"))
    bus.scope_open(conn, root_swarm_id="sw-empty", owner_session="p1", tier="B", vision_anchor="v", scope_id="sw-empty")
    with patch.object(preflight, "run_preflight") as spy:
        doc = glue.scope_manifest(conn, bus, "sw-empty", project_root="")
    assert spy.call_count == 0
    assert doc == {}


def test_ora04_gp706_glue_auto_run_cap_zero_unlimited_and_no_120s_clamp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert glue.AUTO_RUN_CAP == 12
    monkeypatch.setenv("HERMES_SWARM_ORACLE_AUTO_RUN_CAP", "0")
    assert glue._effective_auto_run_cap() == 0

    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "app.js").write_text("const x = 1;\n", encoding="utf-8")
    conn = bus.connect(str(tmp_path / "bus2.db"))
    bus.scope_open(
        conn, root_swarm_id="sw-g", owner_session="p1", tier="B",
        vision_anchor="v", scope_id="sw-g", loop_spec={"project_root": str(proj)},
    )
    step_id = bus.step_create(conn, "sw-g", name="js-step", role_profile="coder", work_packet={"objective": "js"})
    step = bus.step_get(conn, "sw-g", step_id)
    # Seed 12 prior auto-runs — cap=0 must still allow run #13.
    for i in range(12):
        bus.artifact_add(
            conn, "sw-g", "p1", f"evidence:prev-{i}", type_value="evidence",
            body="prev", meta={"auto_run": True, "returncode": 1, "files_fingerprint": f"fp-{i}"},
            step_id=step_id, attempt=1, git_tree_sha=f"sha-{i}",
        )

    seen: dict = {}

    def _fake_run_plan(plan, *, root, manifest, timeout_s, visual_options=None):
        seen["timeout_s"] = timeout_s
        return {
            "ok": False,
            "checks": [{"file": f"f{i}", "check": "c", "ok": False, "detail": "d"} for i in range(26)],
            "failures": [f"fail-{i}" for i in range(10)],
            "elapsed_ms": 12,
            "degraded": False,
        }

    with patch.object(builtins, "run_plan", side_effect=_fake_run_plan):
        res = glue.run_evidence(
            conn, bus, "sw-g", step, cwd=str(proj), producer_session="p1",
            attempt=1, files_changed=["app.js"], root=str(proj), timeout_s=240.0,
        )

    assert seen["timeout_s"] == 240.0
    assert res["ok"] is False
    assert res["passed"] is False
    assert res["total_failures"] == 10
    assert res["failures_truncated"] is True
    assert len(res["failures"]) == 8
    assert res["total_checks"] == 26
    assert res["checks_truncated"] is True
    assert len(res["checks"]) == 24


# ── ORA-09: _oracles/forensics.py ────────────────────────────────────────────


def test_ora09_badge_summary_prints_first_unsupported_and_stat_checks_unit() -> None:
    res = {
        "checked": 2,
        "supported": 1,
        "unsupported": 1,
        "claims": [
            {"claim": "missing claim first", "supported": False},
            {"claim": "verified claim last", "supported": True},
        ],
    }
    summary = forensics.badge_summary(res)
    assert "missing claim first" in summary
    assert "verified claim last" not in summary

    ok_false, _ = forensics._match_source(
        "stat", "$42 million", "server listens on port 42", "server listens on port 42", {"42"}, [("log", "port 42")]
    )
    assert ok_false is False
    ok_true, _ = forensics._match_source(
        "stat", "$42 million", "revenue was $42 million", "revenue was $42 million", {"42"}, [("doc", "revenue was $42 million")]
    )
    assert ok_true is True


# ── ORA-10: _oracles/doc_file_auditor.py ─────────────────────────────────────


def test_ora10_strip_code_spans_avoids_false_todo_placeholder_in_html(tmp_path: Path) -> None:
    html_file = tmp_path / "doc.html"
    html_file.write_text(
        "<!doctype html><html><head><title>Spec</title></head>"
        "<body><h1>Syntax</h1><p>Parser handles <code>TODO:</code> and <pre>TBD</pre> markers.</p></body></html>",
        encoding="utf-8",
    )
    res = doc_auditor.audit_html(html_file)
    placeholder_findings = [f for f in (res.get("findings") or []) if f.get("type") == "placeholder"]
    assert placeholder_findings == []


# ── ORA-06: _oracles/obligation_auditor.py ───────────────────────────────────


def test_ora06_verify_readme_and_cli_default_skip_exec_and_report_truncation(tmp_path: Path) -> None:
    (tmp_path / "README.md").write_text(
        "# App\n```bash\n" + "\n".join(f"python -c 'print({i})'" for i in range(10)) + "\n```\n",
        encoding="utf-8",
    )
    (tmp_path / "cli.py").write_text("import argparse\nparser = argparse.ArgumentParser()\n", encoding="utf-8")

    r_default = obligation_auditor.verify_readme_commands(tmp_path)
    assert r_default["skipped_execution"] is True
    assert r_default["ran"] == []
    assert r_default["total_commands"] == 10

    c_default = obligation_auditor.verify_cli_commands(tmp_path)
    assert c_default["skipped_execution"] is True
    assert c_default["total_candidates"] == 1

    r_exec = obligation_auditor.verify_readme_commands(
        tmp_path,
        commands=[{"command": f'"{sys.executable}" -c "print({i})"', "line": i + 1} for i in range(10)],
        allow_exec_probes=True,
    )
    assert r_exec["total_commands"] == 10
    assert r_exec["truncated_count"] == 2
    assert len(r_exec["ran"]) == 8


# ── AUD7-09: _devops/iac_guard.py false positives ────────────────────────────


@pytest.mark.parametrize(
    "command",
    [
        'python -c "import subprocess; print(\'terraform plan\')"',
        "terraform -chdir infra plan",
        "helm -f values.yaml list",
        "gcloud projects get-iam-policy my-proj",
    ],
)
def test_aud709_iac_guard_allows_readonly_false_positive_traps(command: str) -> None:
    res = iac_guard.classify_command(command)
    assert res["decision"] in ("allow", "pass"), f"expected allow/pass for {command!r}, got {res}"


def test_aud709_iac_guard_still_blocks_from_subprocess_import_and_get_credentials() -> None:
    r1 = iac_guard.classify_command('python -c "from subprocess import run; run([\'terraform\', \'apply\'])"')
    assert r1["decision"] == "outbox", r1
    r2 = iac_guard.classify_command("gcloud container clusters get-credentials my-cluster")
    assert r2["decision"] == "outbox", r2
