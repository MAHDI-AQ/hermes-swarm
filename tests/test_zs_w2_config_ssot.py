"""Wave ZS-W2 (Lane W2-E) tests: canonical coerce_bool, swarm_bus_root parity, commit hygiene getter."""

from __future__ import annotations

from pathlib import Path

import pytest

from _kit import load

policies = load("policies")
p_cfg = load("_policies.config")
h_cfg = load("_hooks.config")
b_lin = load("_bus.lineage")
path_utils = load("path_utils")


def test_hooks_config_reuses_canonical_coerce_bool():
    assert h_cfg._coerce_bool is p_cfg.coerce_bool
    assert h_cfg._coerce_bool("yes", False) is True
    assert h_cfg._coerce_bool("off", True) is False
    assert h_cfg._coerce_bool("y", False) is True
    assert h_cfg._coerce_bool("n", True) is False
    assert h_cfg._coerce_bool("bogus", True) is True


def test_swarm_bus_root_signature_compat(tmp_path: Path):
    hh = tmp_path / "hermes_home"
    hh.mkdir()
    expected = (hh / "plugin-data" / "swarm-bus").resolve()
    assert path_utils.swarm_bus_root(home=hh).resolve() == expected
    assert b_lin.swarm_bus_root(home=hh).resolve() == expected
    db_file = expected / "swarm_bus.db"
    assert b_lin.swarm_bus_root(db_file).resolve() == expected


def test_get_commit_hygiene_limits_honors_zero_override_and_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    hh = tmp_path / "hh"
    hh.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(hh))
    monkeypatch.delenv("HERMES_SWARM_MAX_SINGLE_FILE_COMMIT_BYTES", raising=False)
    monkeypatch.delenv("HERMES_SWARM_NOTEBOOK_OUTPUT_STRIP_BYTES", raising=False)
    limits = h_cfg.get_commit_hygiene_limits()
    assert limits == {"max_single_file_commit_bytes": 0, "notebook_output_strip_bytes": 0}

    monkeypatch.setenv("HERMES_SWARM_MAX_SINGLE_FILE_COMMIT_BYTES", "524288")
    monkeypatch.setenv("HERMES_SWARM_NOTEBOOK_OUTPUT_STRIP_BYTES", "131072")
    limits_env = h_cfg.get_commit_hygiene_limits()
    assert limits_env == {"max_single_file_commit_bytes": 524288, "notebook_output_strip_bytes": 131072}
