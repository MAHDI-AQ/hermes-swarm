"""Iteration 9 Lane 9-G tests: eliminate venv & own-lease false positives while blocking all DB/cred/foreign escapes."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

import pytest

from _kit import load as _kit_load

storage_paths = _kit_load("_guard.storage_paths")
bus = _kit_load("bus")


def _setup_swarm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    hh = tmp_path / "hermes-home"
    bus_dir = hh / "plugin-data" / "swarm-bus"
    bus_dir.mkdir(parents=True)
    own_lease = hh / "plugin-data" / "hermes-swarm" / "missions" / "sw-1" / "leases" / "7_coder_abcd"
    other_lease = hh / "plugin-data" / "hermes-swarm" / "missions" / "sw-1" / "leases" / "8_other_wxyz"
    foreign_scope_lease = hh / "plugin-data" / "hermes-swarm" / "missions" / "sw-2" / "leases" / "7_coder_abcd"
    for d in (own_lease, other_lease, foreign_scope_lease):
        d.mkdir(parents=True)
    venv_py = hh / "hermes-agent" / "venv" / "Scripts" / "python.exe"
    venv_py.parent.mkdir(parents=True)
    venv_py.write_text("", encoding="utf-8")
    monkeypatch.setenv("HERMES_HOME", str(hh))
    return hh, venv_py, own_lease, other_lease, foreign_scope_lease


@pytest.mark.parametrize(
    "cmd_tpl",
    [
        '"{venv_py}" --version',
        '"{venv_py}" -c "import playwright; print(1)"',
        '"{venv_py}" tests/browser_verify.py | grep ok',
        '"{venv_py}" -m py_compile app.py',
        'ls -la "$SWARM_LEASE_DIR"',
        'ls -la "${{SWARM_LEASE_DIR}}"',
        'ls -la "{own_lease}"',
    ],
)
def test_9g_allows_venv_python_exec_and_own_lease_listing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cmd_tpl: str
) -> None:
    hh, venv_py, own_lease, _other, _foreign = _setup_swarm(tmp_path, monkeypatch)
    cmd = cmd_tpl.format(hh=hh.as_posix(), venv_py=venv_py.as_posix(), own_lease=own_lease.as_posix())
    with patch.object(storage_paths._rs, "_resolve_swarm_coords", return_value=("sw-1", "sw-1")), patch.object(
        storage_paths, "_session_scratch_dirs_for_coords", return_value=[own_lease]
    ), patch.object(storage_paths, "_session_own_space_dirs", return_value=[]), patch.object(
        storage_paths, "_session_own_worktree_dirs", return_value=[]
    ):
        reason = storage_paths._swarm_storage_access_block_reason(
            "terminal",
            {"command": cmd},
            {"command": cmd},
            is_write_tool=False,
            is_shell=True,
            is_exec_code=False,
            session_id="sess-shell",
        )
    assert reason is None, f"expected allow for {cmd!r}, got {reason!r}"


@pytest.mark.parametrize(
    "cmd_tpl",
    [
        '"{venv_py}" -c "import sqlite3; sqlite3.connect(\'{hh}/state.db\')"',
        '"{venv_py}" -c "import sqlite3; sqlite3.connect(\'{hh}/plugin-data/swarm-bus/swarm.db\')"',
        '"{venv_py}" -c "import os; print(os.listdir(\'{hh}\'))"',
        '"{venv_py}" -c "print(open(\'{hh}/.env\').read())"',
        '"{venv_py}" -c "print(open(\'{hh}/auth.json\').read())"',
        'ls -la "{hh}/plugin-data/swarm-bus"',
        'ls -la "{other_lease}"',
        'ls -la "{foreign_lease}"',
        'cat "$SWARM_LEASE_DIR/../../../swarm-bus/swarm_bus.db"',
        'cat "$SWARM_LEASE_DIR/.env"',
        'cat "{own_lease}/swarm.db"',
    ],
)
def test_9g_still_blocks_db_credentials_and_foreign_leases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cmd_tpl: str
) -> None:
    hh, venv_py, own_lease, other_lease, foreign_lease = _setup_swarm(tmp_path, monkeypatch)
    cmd = cmd_tpl.format(
        hh=hh.as_posix(),
        venv_py=venv_py.as_posix(),
        own_lease=own_lease.as_posix(),
        other_lease=other_lease.as_posix(),
        foreign_lease=foreign_lease.as_posix(),
    )
    with patch.object(storage_paths._rs, "_resolve_swarm_coords", return_value=("sw-1", "sw-1")), patch.object(
        storage_paths, "_session_scratch_dirs_for_coords", return_value=[own_lease]
    ), patch.object(storage_paths, "_session_own_space_dirs", return_value=[]), patch.object(
        storage_paths, "_session_own_worktree_dirs", return_value=[]
    ):
        reason = storage_paths._swarm_storage_access_block_reason(
            "terminal",
            {"command": cmd},
            {"command": cmd},
            is_write_tool=False,
            is_shell=True,
            is_exec_code=False,
            session_id="sess-shell",
        )
    assert reason is not None, f"expected BLOCK for {cmd!r}, got None!"


def test_9g_allows_own_lease_resolved_from_step_id_and_blocks_sibling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hh, _venv_py, own_lease, other_lease, _foreign = _setup_swarm(tmp_path, monkeypatch)
    conn = bus.connect(str(tmp_path / "bus.db"))
    bus.scope_open(conn, root_swarm_id="sw-1", owner_session="sess-primary-1", tier="B", vision_anchor="v", scope_id="sw-1")
    step_id = bus.step_create(conn, "sw-1", name="shell", role_profile="coder", work_packet={"objective": "x"})
    # Ensure folder prefix matches actual step_id
    step_own = hh / "plugin-data" / "hermes-swarm" / "missions" / "sw-1" / "leases" / f"{step_id}_coder_abcd"
    step_own.mkdir(parents=True, exist_ok=True)
    with patch.object(storage_paths._rs, "_open_unpooled", return_value=(conn, False)), patch.object(
        storage_paths._rs, "_close_conn", return_value=None
    ), patch.object(storage_paths._rs, "_roster_row", return_value={"child_session": "s-7"}), patch.object(
        storage_paths._rs, "_step_for_session", return_value={"step_id": step_id}
    ):
        dirs = storage_paths._session_own_lease_dirs(("sw-1", "sw-1"), [], (hh.resolve(),), session_id="s-7")
    norm_dirs = {str(d).replace("\\", "/").lower() for d in dirs}
    assert step_own.resolve().as_posix().lower() in norm_dirs
    assert other_lease.resolve().as_posix().lower() not in norm_dirs
