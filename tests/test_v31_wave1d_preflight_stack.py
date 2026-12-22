"""Wave 1D — Stack-aware preflight, worker prompt neutrality, explicit workspace root & QA runtime gating."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from _kit import load

bus = load("bus")
tools = load("tools")
loop_driver = load("loop_driver")
preflight = load("_oracles.preflight")
work_packet = load("_runner.work_packet")
worker_packet = load("_runner.packets.worker")
submit_mod = load("_tools.submit")
layout = load("_brain.layout")


def _open_scope(conn, scope_id: str, project_root: Path, *, loop_extra: dict | None = None, oracle_manifest: dict | None = None) -> None:
    lp = {"project_root": str(project_root), "cwd": str(project_root), **(loop_extra or {})}
    bus.scope_open(
        conn,
        root_swarm_id=scope_id,
        owner_session="pri_w1d",
        tier="B",
        vision_anchor={"goal": "Build and verify target project"},
        loop_spec=lp,
        plan_json={},
    )
    if oracle_manifest is not None:
        conn.execute(
            "UPDATE scopes SET oracle_manifest_json=? WHERE scope_id=?",
            (json.dumps(oracle_manifest), scope_id),
        )
        conn.commit()


@pytest.fixture()
def conn(tmp_path, monkeypatch):
    home = tmp_path / "hermes_home"
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    for var in ("HERMES_SWARM_DB", "HERMES_SWARM_DB_PATH", "HERMES_SWARM_BUS_DB"):
        monkeypatch.delenv(var, raising=False)
    db = bus.db_path()
    c = bus.connect(db)
    try:
        yield c
    finally:
        bus.close_pooled(db)


# ---------------------------------------------------------------------------
# 1. Stack-aware preflight.probe_toolchain() / run_preflight()
# ---------------------------------------------------------------------------
def test_preflight_empty_dir_has_no_pytest_or_ruff(tmp_path):
    empty = tmp_path / "empty_space"
    empty.mkdir()

    manifest = preflight.probe_toolchain(str(empty))
    assert manifest["has_python_project"] is False
    assert manifest["has_test_suite"] is False
    assert "pytest" not in manifest["runners"]
    assert "ruff" not in manifest["runners"]
    assert not any("pytest" in c or "ruff" in c for c in manifest["commands"])
    assert manifest["commands"] == []


def test_preflight_pure_html_css_js_has_no_pytest_or_ruff(tmp_path):
    game = tmp_path / "ricochet_core"
    (game / "js").mkdir(parents=True)
    (game / "css").mkdir(parents=True)
    (game / "index.html").write_text("<!doctype html><title>Ricochet Core</title>", encoding="utf-8")
    (game / "js" / "app.js").write_text("console.log('ready');\n", encoding="utf-8")
    (game / "css" / "style.css").write_text("body { margin: 0; }\n", encoding="utf-8")

    manifest = preflight.probe_toolchain(str(game))
    assert manifest["has_python_project"] is False
    assert manifest["has_test_suite"] is False
    assert "pytest" not in manifest["runners"]
    assert "ruff" not in manifest["runners"]
    assert manifest["commands"] == []


def test_preflight_node_package_gates_ruff_and_playwright_local_bin(tmp_path, monkeypatch):
    app = tmp_path / "web_app"
    app.mkdir()
    (app / "package.json").write_text(
        json.dumps(
            {
                "scripts": {"test": "node --test"},
                "devDependencies": {"playwright": "^1.48.0"},
            }
        ),
        encoding="utf-8",
    )
    (app / "playwright.config.ts").write_text("export default {};\n", encoding="utf-8")

    monkeypatch.setattr(
        preflight,
        "_which",
        lambda name: f"/fake/bin/{name}" if name in ("node", "npm", "ruff", "git") else "",
    )
    # Isolate host npx cache & Python playwright so this test verifies local node_modules/.bin gating.
    monkeypatch.setattr(preflight, "_find_npx_playwright", lambda: "")
    monkeypatch.setattr(preflight, "_module_available", lambda name: False)

    manifest = preflight.probe_toolchain(str(app))
    assert manifest["has_python_project"] is False
    assert "pytest" not in manifest["runners"]
    assert "ruff" not in manifest["runners"]
    assert manifest["runners"]["playwright"]["available"] is False
    assert "npx playwright test" not in manifest["commands"]
    assert manifest["runners"]["npm_test"]["available"] is True
    assert manifest["has_test_suite"] is True
    assert manifest["commands"][0] == "npm test --silent"

    # Once local node_modules/.bin/playwright exists, playwright becomes available.
    pw_bin = app / "node_modules" / ".bin" / "playwright"
    pw_bin.parent.mkdir(parents=True, exist_ok=True)
    pw_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    manifest2 = preflight.probe_toolchain(str(app))
    assert manifest2["runners"]["playwright"]["available"] is True
    assert "npx playwright test" in manifest2["commands"]


def test_preflight_python_project_detects_pytest_and_prefers_project_venv(tmp_path):
    py_cfg_dir = tmp_path / "py_cfg"
    py_cfg_dir.mkdir()
    (py_cfg_dir / "pyproject.toml").write_text("[tool.pytest.ini_options]\n", encoding="utf-8")

    m_cfg = preflight.probe_toolchain(str(py_cfg_dir))
    assert m_cfg["has_python_project"] is True
    assert m_cfg["has_test_suite"] is True
    assert m_cfg["runners"]["pytest"]["available"] is True
    assert any(c.endswith(" -m pytest -q") for c in m_cfg["commands"]), m_cfg["commands"]

    # Loose app.py (no pyproject.toml) also counts as a Python project.
    py_file_dir = tmp_path / "py_file"
    py_file_dir.mkdir()
    (py_file_dir / "app.py").write_text("x = 1\n", encoding="utf-8")
    m_file = preflight.probe_toolchain(str(py_file_dir))
    assert m_file["has_python_project"] is True
    assert m_file["runners"]["pytest"]["available"] is True

    # Project-local .venv pytest takes precedence over host python -m pytest.
    venv_bin = py_cfg_dir / ".venv" / "bin" / "pytest"
    venv_bin.parent.mkdir(parents=True, exist_ok=True)
    venv_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    m_venv = preflight.probe_toolchain(str(py_cfg_dir))
    assert m_venv["runners"]["pytest"]["available"] is True
    assert m_venv["runners"]["pytest"]["command"] == ".venv/bin/pytest -q"
    assert m_venv["runners"]["pytest"]["source"].startswith("venv:")


def test_preflight_orders_configured_non_python_stack_first(tmp_path, monkeypatch):
    mixed = tmp_path / "node_with_helper_py"
    mixed.mkdir()
    (mixed / "package.json").write_text(json.dumps({"scripts": {"test": "vitest run"}}), encoding="utf-8")
    (mixed / "helper.py").write_text("print('tool')\n", encoding="utf-8")
    monkeypatch.setattr(
        preflight,
        "_which",
        lambda name: f"/fake/bin/{name}" if name in ("node", "npm", "git") else "",
    )

    manifest = preflight.probe_toolchain(str(mixed))
    assert manifest["commands"][0] == "npm test --silent"

    rust_dir = tmp_path / "rust_repo"
    rust_dir.mkdir()
    (rust_dir / "Cargo.toml").write_text("[package]\nname='demo'\n", encoding="utf-8")
    monkeypatch.setattr(preflight, "_which", lambda name: f"/fake/bin/{name}" if name in ("cargo", "git") else "")
    m_rust = preflight.probe_toolchain(str(rust_dir))
    assert m_rust["has_python_project"] is False
    assert m_rust["commands"] == ["cargo test --quiet"]
    assert m_rust["has_test_suite"] is True


# ---------------------------------------------------------------------------
# 2. Worker prompt neutrality & explicit workspace root
# ---------------------------------------------------------------------------
def test_worker_guidance_is_stack_neutral():
    text_default = worker_packet.guidance({"can_write": True, "scratch_dir": "/tmp/scratch"})
    assert "run pytest" not in text_default.lower()
    assert "proportional high-signal tests" in text_default or "run the project's test/verification checks in consolidated passes" in text_default

    text_cmd = worker_packet.guidance(
        {"can_write": True, "scratch_dir": "/tmp/scratch", "acceptance_cmd": "node --check js/app.js"}
    )
    assert "run pytest" not in text_cmd.lower()
    assert "run `node --check js/app.js` in consolidated passes" in text_cmd


def test_html_js_worker_packet_has_no_pytest_and_explicit_workspace_root(conn, tmp_path):
    space = tmp_path / "spaces" / "ricochet-core"
    (space / "js").mkdir(parents=True)
    (space / "index.html").write_text("<!doctype html><html></html>", encoding="utf-8")
    (space / "js" / "app.js").write_text("export const v = 1;\n", encoding="utf-8")

    sid = "sw-w1d-html-worker"
    _open_scope(conn, sid, space, loop_extra={"space_path": str(space), "space_kind": "topic"})
    step_id = work_packet._create_step(
        conn,
        sid,
        name="frontend-1",
        role_profile="coder",
        objective="Implement the canvas physics loop in js/app.js",
        allowed_paths=["index.html", "js/app.js"],
    )

    text = work_packet.compile_work_packet(conn, sid, step_id)
    assert "run pytest" not in text.lower()
    assert "python -m pytest" not in text
    assert f"Workspace root: {space} (exported as SWARM_WORKSPACE_ROOT)." in text
    assert "Create and edit deliverables inside this directory — never in $HOME or parent folders." in text


def test_workspace_root_directive_skipped_when_project_root_is_home(conn):
    home = Path.home().resolve()
    sid = "sw-w1d-home-root"
    _open_scope(conn, sid, home)
    step_id = work_packet._create_step(
        conn,
        sid,
        name="coder-home",
        role_profile="coder",
        objective="Draft notes",
        allowed_paths=["notes.md"],
    )
    text = work_packet.compile_work_packet(conn, sid, step_id)
    assert "Workspace root:" not in text


# ---------------------------------------------------------------------------
# 3. Stack-aware QA runtime hint on verifier packets
# ---------------------------------------------------------------------------
def test_verifier_packet_gates_python_qa_runtime_hint_on_stack(conn, tmp_path):
    html_dir = tmp_path / "html_site"
    html_dir.mkdir()
    (html_dir / "index.html").write_text("<!doctype html><title>Site</title>", encoding="utf-8")

    sid_js = "sw-w1d-ver-js"
    _open_scope(conn, sid_js, html_dir)
    step_js = bus.step_create(
        conn,
        sid_js,
        "verifier-js",
        role_profile="verifier",
        lane_key="verifier-js",
        work_packet={
            "objective": "Verify index.html renders with zero console errors",
            "project_root": str(html_dir),
            "review_paths": ["index.html"],
        },
    )
    pkt_js = work_packet.compile_work_packet(conn, sid_js, step_js)
    assert ".venv python/pytest" not in pkt_js
    assert "PYTHONDONTWRITEBYTECODE" not in pkt_js

    py_dir = tmp_path / "py_service"
    py_dir.mkdir()
    (py_dir / "pyproject.toml").write_text("[tool.pytest.ini_options]\n", encoding="utf-8")
    (py_dir / "app.py").write_text("def ok(): return True\n", encoding="utf-8")

    sid_py = "sw-w1d-ver-py"
    _open_scope(conn, sid_py, py_dir)
    step_py = bus.step_create(
        conn,
        sid_py,
        "verifier-py",
        role_profile="verifier",
        lane_key="verifier-py",
        work_packet={
            "objective": "Verify app.py unit tests",
            "project_root": str(py_dir),
            "review_paths": ["app.py"],
        },
    )
    pkt_py = work_packet.compile_work_packet(conn, sid_py, step_py)
    assert "- QA runtime: Run project .venv python/pytest with PYTHONDONTWRITEBYTECODE=1" in pkt_py


# ---------------------------------------------------------------------------
# 4. RAM-first directive never conflicts with disk-lease suffix
# ---------------------------------------------------------------------------
def test_ram_first_directive_never_conflicts_with_disk_lease_packet(conn, tmp_path):
    ws = tmp_path / "ws_brain"
    ws.mkdir()
    sid = "sw-w1d-ram-lease"
    bus.scope_open(
        conn,
        root_swarm_id=sid,
        owner_session="pri_w1d",
        tier="B",
        vision_anchor={"goal": "Lean scope"},
        loop_spec={"project_root": str(ws), "cwd": str(ws), "needs_coordinator": False, "max_waves": 1},
        plan_json={"needs_coordinator": False, "waves": 1},
    )
    lease_dir = tmp_path / "lease_01"
    lease_dir.mkdir()
    step_id = bus.step_create(
        conn,
        sid,
        "builder-1",
        role_profile="coder",
        lane_key="builder-1",
        work_packet={
            "objective": "Write index.html",
            "project_root": str(ws),
            "allowed_paths": ["index.html"],
            "brain_lease_dir": str(lease_dir),
        },
    )
    pkt = work_packet.compile_work_packet(conn, sid, step_id)
    assert "no $SWARM_LEASE_DIR/COMPASS.md" not in pkt
    assert f"COMPASS: {str(lease_dir).rstrip('/')}/COMPASS.md" in pkt


# ---------------------------------------------------------------------------
# 5. Stack-neutral evidence-gate rejection hint in _tools/submit.py
# ---------------------------------------------------------------------------
def test_submit_evidence_gate_hint_is_stack_neutral(conn, tmp_path):
    ws = tmp_path / "ws_submit"
    ws.mkdir()
    sid = "sw-w1d-submit"
    _open_scope(conn, sid, ws)
    step_id = work_packet._create_step(
        conn,
        sid,
        name="coder-1",
        role_profile="coder",
        objective="Build index.html",
        allowed_paths=["index.html"],
    )
    step = bus.step_get(conn, sid, step_id)
    raw = submit_mod._format_evidence_gate_fail(
        conn,
        sid,
        step,
        step_id,
        "w_sub",
        1,
        {"reason": "missing verification command", "runner_evidence_required": True},
    )
    payload = json.loads(raw)
    assert payload["ok"] is False
    assert payload["error_code"] == "evidence_not_verification"
    hint = str(payload.get("next") or "")
    assert "pytest" not in hint.lower()
    assert "real verification command for this project" in hint.lower()
