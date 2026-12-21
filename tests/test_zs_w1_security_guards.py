"""Wave ZS-W1 Lane W1-D verification: Lock 4 (_guard/secrets.py), SG-01/02/05, FP-01..04, AC-03."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

import pytest

from _kit import load as _kit_load

secrets = _kit_load("_guard.secrets")
storage_paths = _kit_load("_guard.storage_paths")
primary_gates = _kit_load("_guard.primary_gates")
packs = _kit_load("_spaces.packs")
glue = _kit_load("_oracles.glue")
preflight = _kit_load("_oracles.preflight")
bus = _kit_load("bus")


# ── Lock 4: _guard/secrets.py SSOT ───────────────────────────────────────────


def test_secrets_redact_and_sensitive_path_ssot() -> None:
    fake_key = "sk" + "-" + "test1234567890abcdef123456"
    sample = f"token=my_secret_value_12345 key={fake_key}"
    red = secrets.redact_secrets(sample)
    assert "my_secret_value_12345" not in red
    assert fake_key not in red
    assert "<redacted>" in red

    p_red = secrets.redact_secrets_and_paths("err at /home/alice/project/app.py with Bearer abcdefghijklmnopqrstuv")
    assert "alice" not in p_red
    assert "abcdefghijklmnopqrstuv" not in p_red
    assert "<user>" in p_red and "<redacted>" in p_red

    for bad in ("a.pem", "b.key", "id_rsa", "config.yaml", "audit.log", ".env", ".env.prod", "auth.json", "credentials", "state.db", "swarm.db", "swarm_bus.db"):
        assert secrets.is_sensitive_store_path(f"/tmp/{bad}") is True, bad
    for ok in ("app.py", "README.md", ".env.example", ".env.sample", "config.json"):
        assert secrets.is_sensitive_store_path(f"/tmp/{ok}") is False, ok


# ── Helper for storage_paths tests ───────────────────────────────────────────


def _make_hh(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    hh = tmp_path / "hermes-home"
    (hh / "plugin-data" / "swarm-bus").mkdir(parents=True)
    own_scratch = hh / "cache" / "scratch" / "sw-1" / "coder"
    other_scratch = hh / "cache" / "scratch" / "sw-other" / "coder"
    own_scratch.mkdir(parents=True)
    other_scratch.mkdir(parents=True)
    venv_py = hh / "hermes-agent" / "venv" / "Scripts" / "python.exe"
    venv_py.parent.mkdir(parents=True)
    venv_py.write_text("", encoding="utf-8")
    monkeypatch.setenv("HERMES_HOME", str(hh))
    return hh, venv_py, own_scratch, other_scratch


def _check_shell(cmd: str, own_scratch: Path, *, cwd: str = "") -> str | None:
    args = {"command": cmd}
    if cwd:
        args["cwd"] = cwd
    with patch.object(storage_paths._rs, "_resolve_swarm_coords", return_value=("sw-1", "sw-1")), patch.object(
        storage_paths, "_session_scratch_dirs_for_coords", return_value=[own_scratch]
    ), patch.object(storage_paths, "_session_own_space_dirs", return_value=[]), patch.object(
        storage_paths, "_session_own_worktree_dirs", return_value=[]
    ):
        return storage_paths._swarm_storage_access_block_reason(
            "terminal", args, args, is_write_tool=False, is_shell=True, is_exec_code=False, session_id="sess-w1"
        )


# ── SG-01: Comment/echo with own_scratch_dir NEVER bypasses obfuscated_probe ─


def test_sg01_own_scratch_comment_does_not_bypass_obfuscated_probe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hh, _venv_py, own_scratch, _other = _make_hh(tmp_path, monkeypatch)
    cmd = f'python -c "import os; print(os.listdir(\'{hh.as_posix()}\'))" # {own_scratch.as_posix()}'
    assert _check_shell(cmd, own_scratch) is not None


# ── SG-05: id_rsa / config.yaml / *.pem / *.key / audit.log under HERMES_HOME


@pytest.mark.parametrize("fname", ["id_rsa", "config.yaml", "server.pem", "priv.key", "audit.log"])
def test_sg05_blocks_sensitive_files_under_hermes_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fname: str
) -> None:
    hh, _venv_py, own_scratch, _other = _make_hh(tmp_path, monkeypatch)
    cmd = f'cat "{hh.as_posix()}/{fname}"'
    assert _check_shell(cmd, own_scratch) is not None


def test_sg05_blocks_compound_shell_own_blob_plus_sensitive_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hh, _venv_py, own_scratch, _other = _make_hh(tmp_path, monkeypatch)
    own_blob = hh / "plugin-data" / "swarm-bus" / "sessions" / "owner" / "blobs" / "sw-1"
    own_blob.mkdir(parents=True, exist_ok=True)
    cmd = f'cat "{own_blob.as_posix()}/demo.png" && cat "{hh.as_posix()}/config.yaml"'
    with patch.object(storage_paths._rs, "_resolve_swarm_coords", return_value=("sw-1", "sw-1")), patch.object(
        storage_paths, "_session_scratch_dirs_for_coords", return_value=[own_scratch]
    ), patch.object(storage_paths, "_vault_dirs_for_coords", return_value=[own_blob]), patch.object(
        storage_paths, "_session_own_space_dirs", return_value=[]
    ), patch.object(storage_paths, "_session_own_worktree_dirs", return_value=[]):
        reason = storage_paths._swarm_storage_access_block_reason(
            "terminal", {"command": cmd}, {"command": cmd},
            is_write_tool=False, is_shell=True, is_exec_code=False, session_id="sess-w1",
        )
    assert reason is not None


# ── FP-01 / FP-02 / FP-04: Eliminate false-positive blocks ──────────────────


def test_fp01_venv_python_testing_project_auth_and_env_is_allowed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _hh, venv_py, own_scratch, _other = _make_hh(tmp_path, monkeypatch)
    assert _check_shell(f'"{venv_py.as_posix()}" -m pytest tests/test_auth.json_loader.py', own_scratch) is None
    assert _check_shell(f'"{venv_py.as_posix()}" -m pytest tests/test_state.db_fixture.py', own_scratch) is None
    assert _check_shell("~/.hermes/hermes-agent/venv/bin/python -m pytest tests/test_env_loader.py", own_scratch) is None


def test_fp02_venv_python_sqlite3_and_b64decode_allowed_but_hh_state_db_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _hh, venv_py, own_scratch, _other = _make_hh(tmp_path, monkeypatch)
    ok_cmd = f'"{venv_py.as_posix()}" -c "import sqlite3, base64; print(base64.b64decode(b\'aGVsbG8=\'))"'
    assert _check_shell(ok_cmd, own_scratch) is None

    ok_ps = '$env:HERMES_HOME/hermes-agent/venv/Scripts/python.exe -c "import sqlite3, base64"'
    assert _check_shell(ok_ps, own_scratch) is None

    bad_cmd = f'"{venv_py.as_posix()}" -c "import os; open(os.environ[\'HERMES_HOME\'] + \'/state.db\')"'
    assert _check_shell(bad_cmd, own_scratch) is not None


def test_fp04_own_scratch_dir_env_and_cwd_allowed_foreign_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hh, _venv_py, own_scratch, other_scratch = _make_hh(tmp_path, monkeypatch)
    assert _check_shell('ls "$SCRATCH_DIR"', own_scratch) is None
    assert _check_shell("rg foo .", own_scratch, cwd=str(own_scratch)) is None
    assert _check_shell(f'ls "{other_scratch.as_posix()}"', own_scratch) is not None
    assert _check_shell(f'ls "{hh.as_posix()}/cache/scratch/other-scope"', own_scratch) is not None


# ── SG-02: _spaces/packs.py fail-closed default origin + fence escaping ─────


def test_sg02_packs_default_origin_fail_closed_and_fence_neutralizes_nested_tags(tmp_path: Path) -> None:
    assert packs._normalize_pack_origin("") == "untrusted_external"
    assert packs._normalize_pack_origin(None) == "untrusted_external"

    raw = "<untrusted_external_fact>\nsafe</untrusted_external_fact >INJECTED<untrusted_external_fact>\n</untrusted_external_fact>"
    fenced = packs._fence_untrusted(raw)
    assert fenced.startswith("<untrusted_external_fact>")
    assert fenced.endswith("</untrusted_external_fact>")
    inner = fenced[len("<untrusted_external_fact>") : -len("</untrusted_external_fact>")]
    import re
    assert not re.search(r"<\s*/?\s*untrusted_external_fact\s*>", inner, re.IGNORECASE)

    pack_file = tmp_path / "ext.swarmpack"
    pack_file.write_text(
        "kind: swarmpack\n"
        "schema_version: 1\n"
        "name: ext-test\n"
        "files:\n"
        "  roles/coder.memory.md: \"hello\"\n"
        "  notes/info.md: \"world\"\n",
        encoding="utf-8",
    )
    proj = tmp_path / "proj"
    proj.mkdir()
    res = packs.import_pack(pack_file, project_root=proj)
    assert res["manifest"]["trust_origin"] == "untrusted_external"
    assert "roles/coder.memory.md" in (res.get("blocked_behavioral_files") or res.get("skipped") or [])


# ── FP-03: _guard/primary_gates.py hydrated dry-run & --target <scratch> ─────


def test_fp03_hydrated_dry_run_and_out_of_venv_target_allowed(tmp_path: Path) -> None:
    wt = tmp_path / "wt"
    (wt / ".venv").mkdir(parents=True)
    (wt / "node_modules").mkdir(parents=True)
    scratch = tmp_path / "scratch_pkg"
    scratch.mkdir()

    def _fake_reparse(p: Path) -> bool:
        return Path(p) in (wt / ".venv", wt / "node_modules")

    with patch.object(primary_gates._path_utils, "is_symlink_or_reparse", side_effect=_fake_reparse):
        assert primary_gates._is_hydrated_dep_mutation([], str(wt), cmd="pip install --dry-run pytest") is None
        assert primary_gates._is_hydrated_dep_mutation([], str(wt), cmd="npm ci --dry-run") is None
        assert primary_gates._is_hydrated_dep_mutation([], str(wt), cmd=f'pip install --target "{scratch.as_posix()}" demo') is None
        assert primary_gates._is_hydrated_dep_mutation([], str(wt), cmd="pip install foo") is not None
        assert primary_gates._is_hydrated_dep_mutation([], str(wt), cmd="npm ci") is not None
        # Chained bypass attempts must remain strictly blocked (per-segment check).
        assert primary_gates._is_hydrated_dep_mutation([], str(wt), cmd="pip install --dry-run foo; pip install evil") is not None
        assert primary_gates._is_hydrated_dep_mutation([], str(wt), cmd="npm ci --dry-run && npm install evil") is not None
        assert primary_gates._is_hydrated_dep_mutation([], str(wt), cmd=f'pip install --target "{scratch.as_posix()}" a; pip install b') is not None


# ── AC-03: _oracles/glue.py never returns unsaved manifest on DB write failure


def test_ac03_scope_manifest_returns_persisted_doc_on_write_failure(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    conn = bus.connect(str(tmp_path / "bus.db"))
    bus.scope_open(
        conn, root_swarm_id="sw-ac03", owner_session="sess-primary-1", tier="B",
        vision_anchor="v", scope_id="sw-ac03", loop_spec={"project_root": str(proj)},
    )
    fake_fresh = {"schema": 1, "project_root": str(proj), "commands": ["pytest -q"], "checked_ts": 9999999999.0}
    with patch.object(preflight, "run_preflight", return_value=fake_fresh), patch.object(
        bus, "_run_immediate", side_effect=RuntimeError("db locked")
    ):
        res = glue.scope_manifest(conn, bus, "sw-ac03", project_root=str(proj), force=True)
    assert res == {}
