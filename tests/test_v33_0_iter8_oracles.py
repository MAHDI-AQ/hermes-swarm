"""Iteration 8B Lane 8B-D1 tests: VER-REDESIGN-06 config key alignment + node --test / Playwright parity."""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path
from unittest.mock import patch

import pytest

from _kit import load as _kit_load

glue = _kit_load("_oracles.glue")
preflight = _kit_load("_oracles.preflight")
bus = _kit_load("bus")


def test_ver_redesign_06_env_canonical_and_legacy_alias(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HERMES_SWARM_AUTO_ORACLE_RUN_CAP", raising=False)
    monkeypatch.delenv("HERMES_SWARM_ORACLE_AUTO_RUN_CAP", raising=False)
    monkeypatch.setenv("HERMES_SWARM_AUTO_ORACLE_RUN_CAP", "0")
    assert glue._effective_auto_run_cap() == 0

    # Canonical env wins over legacy alias.
    monkeypatch.setenv("HERMES_SWARM_ORACLE_AUTO_RUN_CAP", "5")
    assert glue._effective_auto_run_cap() == 0

    # Legacy alias still works when canonical env is unset.
    monkeypatch.delenv("HERMES_SWARM_AUTO_ORACLE_RUN_CAP", raising=False)
    assert glue._effective_auto_run_cap() == 5


def test_ver_redesign_06_runtime_config_auto_oracle_run_cap_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HERMES_SWARM_AUTO_ORACLE_RUN_CAP", raising=False)
    monkeypatch.delenv("HERMES_SWARM_ORACLE_AUTO_RUN_CAP", raising=False)

    fake_cfg = types.SimpleNamespace(
        get_runtime_config_snapshot=lambda: {
            "values": {"auto_oracle_run_cap": 0, "oracle_auto_run_cap": 3}
        }
    )
    fake_hooks = types.SimpleNamespace(config=fake_cfg)
    root_pkg = (glue.__package__ or "").rsplit(".", 1)[0]
    hooks_pkg_key = f"{root_pkg}._hooks" if root_pkg else "_hooks"
    hooks_cfg_key = f"{hooks_pkg_key}.config"
    with patch.dict(
        sys.modules,
        {
            "_hooks": fake_hooks,
            "_hooks.config": fake_cfg,
            hooks_pkg_key: fake_hooks,
            hooks_cfg_key: fake_cfg,
        },
    ):
        assert glue._effective_auto_run_cap() == 0


def test_ver_redesign_06_retry_blocked_message_cites_canonical_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HERMES_SWARM_AUTO_ORACLE_RUN_CAP", "1")
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "app.js").write_text("const ok = true;\n", encoding="utf-8")
    conn = bus.connect(str(tmp_path / "bus.db"))
    bus.scope_open(
        conn, root_swarm_id="sw-cap", owner_session="p1", tier="B",
        vision_anchor="v", scope_id="sw-cap", loop_spec={"project_root": str(proj)},
    )
    step_id = bus.step_create(conn, "sw-cap", name="js-step", role_profile="coder", work_packet={"objective": "js"})
    step = bus.step_get(conn, "sw-cap", step_id)
    bus.artifact_add(
        conn, "sw-cap", "p1", "evidence:prev-0", type_value="evidence",
        body="prev", meta={"auto_run": True, "returncode": 1, "files_fingerprint": "fp-0"},
        step_id=step_id, attempt=1, git_tree_sha="sha-0",
    )

    res = glue.run_evidence(
        conn, bus, "sw-cap", step, cwd=str(proj), producer_session="p1",
        attempt=1, files_changed=["app.js"], root=str(proj),
    )
    assert res["ok"] is False
    assert res["no_retry"] is True
    assert "auto_oracle_run_cap=0" in res["retry_blocked_reason"]


def test_preflight_detects_node_test_files_and_script(tmp_path: Path) -> None:
    proj = tmp_path / "node_proj"
    (proj / "tests").mkdir(parents=True)
    (proj / "tests" / "engine.test.mjs").write_text("export {};\n", encoding="utf-8")
    with patch.object(preflight, "_which", side_effect=lambda name: f"/bin/{name}" if name == "node" else ""):
        m_files = preflight.run_preflight(str(proj), cap_s=0)
    assert m_files["runners"]["node_test"]["available"] is True
    assert m_files["runners"]["node_test"]["command"] == "node --test"
    assert "node --test" in m_files["commands"]

    proj2 = tmp_path / "node_pkg"
    proj2.mkdir()
    (proj2 / "package.json").write_text(json.dumps({"scripts": {"test": "node --test"}}), encoding="utf-8")
    with patch.object(preflight, "_which", side_effect=lambda name: f"/bin/{name}" if name == "node" else ""):
        m_pkg = preflight.run_preflight(str(proj2), cap_s=0)
    assert m_pkg["runners"]["node_test"]["available"] is True
    assert m_pkg["runners"]["node_test"]["source"] == "package.json:scripts.test"


def test_preflight_detects_at_playwright_test_and_cjs_config(tmp_path: Path) -> None:
    proj = tmp_path / "pw_proj"
    proj.mkdir()
    (proj / "package.json").write_text(
        json.dumps({"devDependencies": {"@playwright/test": "^1.48.0"}}), encoding="utf-8"
    )
    (proj / "playwright.config.cjs").write_text("module.exports = {};\n", encoding="utf-8")
    with patch.object(preflight, "_which", side_effect=lambda name: f"/bin/{name}" if name == "node" else ""), patch.object(
        preflight, "_find_npx_playwright", return_value=""
    ), patch.object(preflight, "_module_available", return_value=False):
        m = preflight.run_preflight(str(proj), cap_s=0)
    assert "playwright" in m["runners"]
    assert m["runners"]["playwright"]["source"] == "config:playwright.config.cjs"
