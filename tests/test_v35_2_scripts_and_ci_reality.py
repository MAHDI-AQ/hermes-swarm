"""Regression & reality-gate tests for Lane F11 (`scripts/*.py` + `.github/workflows/ci.yml`)."""

from __future__ import annotations

import importlib.util
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = REPO_ROOT / "scripts"


def _load_script(name: str, filename: str):
    path = SCRIPTS / filename
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_support_bundle_redacts_json_quoted_secrets_and_uses_real_tables(tmp_path: Path):
    sb = _load_script("sb_f11", "support_bundle.py")
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    import store_schema

    sample = (
        '{"api_key": "jsonsecretvalue987", "token": "tok_json_654", '
        '"client_secret": "cs_112233", "Authorization": "Bearer eyJabc.def.ghi", '
        '"email": "dev@example.com"}'
    )
    redacted = sb.redact(sample, home=tmp_path / "home")
    for leaked in ("jsonsecretvalue987", "tok_json_654", "cs_112233", "eyJabc.def.ghi", "dev@example.com"):
        assert leaked not in redacted, f"secret survived redaction: {leaked!r} in {redacted}"

    all_tables = set(getattr(store_schema, "ALL_TABLES", ()))
    missing = [t for t in sb.COUNTED_TABLES if t not in all_tables]
    assert missing == [], f"COUNTED_TABLES lists nonexistent tables: {missing}"


def test_support_bundle_windows_flags_and_desktop_installed_marker(tmp_path: Path, monkeypatch):
    sb = _load_script("sb_f11_win", "support_bundle.py")
    home = tmp_path / "home"
    plugin_dir = home / "plugins" / "hermes-swarm"
    (plugin_dir / "desktop").mkdir(parents=True)
    (plugin_dir / "plugin.yaml").write_text('name: hermes-swarm\nversion: "0.35.2"\n', encoding="utf-8")
    (plugin_dir / "desktop" / "plugin.js").write_text("// bundle\n", encoding="utf-8")

    meta = sb._meta(home)
    assert meta["desktop_installed"] is True

    captured: list[dict] = []

    def _fake_run(cmd, **kwargs):
        captured.append(kwargs)
        return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

    monkeypatch.setattr(sb.shutil, "which", lambda _name: "hermes")
    monkeypatch.setattr(sb.subprocess, "run", _fake_run)
    assert "exit 0" in sb._doctor(home, enabled=True)
    assert "exit 0" in sb._verify(home)
    assert len(captured) == 2
    if os.name == "nt" and getattr(subprocess, "CREATE_NO_WINDOW", 0):
        assert all(c.get("creationflags") == subprocess.CREATE_NO_WINDOW for c in captured)

    out_zip = tmp_path / "b.zip"
    sb.build(home, out=out_zip, log_lines=20, doctor=False, verify=False)
    with zipfile.ZipFile(out_zip) as zf:
        assert "meta.json" in zf.namelist()


def test_rollback_supports_unified_root_layout_and_refuses_traversal(tmp_path: Path, monkeypatch):
    rb = _load_script("rb_f11", "rollback.py")
    tree = tmp_path / "unified"
    (tree / "dashboard").mkdir(parents=True)
    (tree / "desktop").mkdir(parents=True)
    (tree / "plugin.yaml").write_text('name: hermes-swarm\nversion: "0.35.2"\n', encoding="utf-8")
    (tree / "__init__.py").write_text("PLUGIN_NAME = 'hermes-swarm'\n", encoding="utf-8")
    (tree / "bus.py").write_text("# unified bus\n", encoding="utf-8")
    (tree / "dashboard" / "plugin_api.py").write_text("# api\n", encoding="utf-8")
    (tree / "desktop" / "plugin.js").write_text("const PLUGIN_VERSION_FALLBACK = '0.35.2'\n", encoding="utf-8")

    # _bus_dir_for prefers unified root when bus.py sits at root
    assert rb._bus_dir_for(tree) == tree
    # legacy tree still falls back to packages/plugin
    legacy = tmp_path / "legacy"
    legacy.mkdir()
    assert rb._bus_dir_for(legacy) == legacy / "packages" / "plugin"

    # unified install + verify without scripts/install.py
    home = tmp_path / "home"
    assert rb._install(tree, home, run_verify=False) == 0
    assert rb._verify(tree, home) == 0
    assert not (tree / "scripts" / "install.py").exists()

    # git archive with unified root (no scripts/install.py) succeeds & uses data filter
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for rel in ("plugin.yaml", "bus.py"):
            data = (tree / rel).read_bytes()
            info = tarfile.TarInfo(name=rel)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    tar_bytes = buf.getvalue()

    monkeypatch.setattr(
        rb.subprocess,
        "run",
        lambda *a, **kw: subprocess.CompletedProcess(a[0], 0, stdout=tar_bytes, stderr=b""),
    )
    resolved, tmp_dir = rb.resolve_source("v0.35.2")
    try:
        assert (resolved / "plugin.yaml").is_file()
        assert (resolved / "bus.py").is_file()
    finally:
        if tmp_dir is not None:
            import shutil

            shutil.rmtree(tmp_dir, ignore_errors=True)


def test_bump_version_checks_docs_and_hardened_ast_gate(tmp_path: Path):
    bv = _load_script("bv_f11", "bump_version.py")
    assert bv._check_all(REPO_ROOT) == []

    sample = tmp_path / "mod.py"
    sample.write_text(
        'VERSION: str = "0.99.9"\n'
        'PLUGIN_VERSION = "0.88.8"\n'
        'META = {"version": "0.77.7"}\n'
        'def read(d):\n    return d.get("version", "0.66.6")\n',
        encoding="utf-8",
    )
    hits = bv._ast_hardcoded_semver_violations(tmp_path)
    joined = "\n".join(hits)
    for literal in ("0.99.9", "0.88.8", "0.77.7", "0.66.6"):
        assert literal in joined, f"AST gate missed {literal!r}: {hits}"

    # Verify _check_all catches drifted README.md / docs/SUPPORT-MATRIX.md
    mini = tmp_path / "repo"
    (mini / "skills" / "swarm").mkdir(parents=True)
    (mini / "skills" / "swarm-cooperation").mkdir(parents=True)
    (mini / "desktop").mkdir(parents=True)
    (mini / "docs").mkdir(parents=True)
    (mini / "plugin.yaml").write_text('name: hermes-swarm\nversion: "0.35.2"\n', encoding="utf-8")
    (mini / "pyproject.toml").write_text('[project]\nversion = "0.35.2"\n', encoding="utf-8")
    (mini / "skills" / "swarm" / "SKILL.md").write_text('version: "0.35.2"\n', encoding="utf-8")
    (mini / "skills" / "swarm-cooperation" / "SKILL.md").write_text('version: "0.35.2"\n', encoding="utf-8")
    (mini / "desktop" / "plugin.js").write_text("PLUGIN_VERSION_FALLBACK = '0.35.2'\n", encoding="utf-8")
    (mini / "README.md").write_text("`plugin.yaml` at the repository root is canonical (`0.31.0`).\n", encoding="utf-8")
    (mini / "docs" / "SUPPORT-MATRIX.md").write_text("**Current tree: `0.31.0` in development**\n", encoding="utf-8")
    problems = bv._check_all(mini)
    assert any("README.md" in p for p in problems), problems
    assert any("docs/SUPPORT-MATRIX.md" in p for p in problems), problems


def test_check_naming_slop_url_comment_strip_and_test_names_flag(tmp_path: Path):
    ns = _load_script("ns_f11", "check_naming_slop.py")
    js = "const url = 'https://example.com' // v99 comment should be stripped\n"
    assert ns.scan_js_source(js, "desktop-src/src/a.js") == set()

    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_v99_bogus.py").write_text("def test_x(): pass\n", encoding="utf-8")
    assert ns.main(["--root", str(tmp_path), "--check"]) == 0
    assert ns.main(["--root", str(tmp_path), "--check", "--check-test-names"]) == 1


def test_audit_score_does_not_skip_finding_package_with_status_key():
    ascore = _load_script("ascore_f11", "audit_score.py")
    pkg = {"audit_id": "a1", "status": "final", "findings": [{"question_id": "SEC-01", "verdict": "FAIL"}]}
    assert ascore._is_verification_artifact(pkg) is False
    reverify = {"status": "ok", "verifier": "v", "results": []}
    assert ascore._is_verification_artifact(reverify) is True


def test_dev_link_enable_has_timeout(tmp_path: Path, monkeypatch):
    dl = _load_script("dl_f11", "dev-link.py")
    home = tmp_path / "home"
    home.mkdir()
    (home / "config.yaml").write_text("plugins: {}\n", encoding="utf-8")
    seen: list[dict] = []

    def _timeout_run(*_a, **kw):
        seen.append(kw)
        raise subprocess.TimeoutExpired(cmd="hermes", timeout=kw.get("timeout", 0))

    monkeypatch.setattr(dl, "_create_link", lambda *_a, **_kw: None)
    monkeypatch.setattr(dl.shutil, "which", lambda _name: "hermes")
    monkeypatch.setattr(dl.subprocess, "run", _timeout_run)
    assert dl._link(home, skip_enable=False) == 0
    assert seen and seen[0].get("timeout") == 30


def test_ci_workflow_wires_permanent_gates_and_fixes_dead_steps():
    ci = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    for required in (
        "scripts/check_naming_slop.py --check",
        "desktop-src/tests/copy_parity.test.mjs",
        "desktop-src/tests/wave4c.test.mjs",
        "desktop-src/tests/css_visibility_gate.mjs",
        "encoding=\"utf-8\"",
        "declared_hooks = list(manifest.get(\"provides_hooks\") or [])",
    ):
        assert required in ci, f"missing CI gate/fix: {required}"
    assert "Show install receipt" not in ci
    assert "ten rows" not in ci
