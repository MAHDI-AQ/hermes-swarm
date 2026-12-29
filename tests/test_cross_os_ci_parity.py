"""Cross-OS and CI parity sentinels (macOS ancestor symlinks, Py 3.11 AST, UTF-8/subprocess, case parity)."""

from __future__ import annotations

import ast
import importlib.util
import json
import os
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from hermes_swarm import (
    swarm_oracles,
    swarm_retro,
    swarm_store,
    swarm_verify,
    swarm_workspace,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
DASH_PATH = REPO_ROOT / "dashboard" / "plugin_api.py"

# Expected Python runtime modules + maintenance scripts audited by AST sentinels.
def _runtime_and_script_files() -> list[Path]:
    files = sorted(
        [
            *REPO_ROOT.glob("swarm_*.py"),
            REPO_ROOT / "__init__.py",
            DASH_PATH,
            *(REPO_ROOT / "scripts").glob("*.py"),
        ]
    )
    return [p for p in files if p.is_file()]


def _load_dashboard_module():
    spec = importlib.util.spec_from_file_location("swarm_dash_cross_os_test", DASH_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _seed_store_run(
    db_path: Path,
    project_root: Path,
    *,
    run_id: str = "run-cross-os",
    effective_mode: str = "shared_scoped",
) -> str:
    store = swarm_store.SwarmStore(db_path)
    created_id = store.create_run(
        session_id="sess-cross-os",
        goal="Cross-OS ancestor symlink parity test",
        workspace_mode="non_git_workspace",
        effective_workspace_mode=effective_mode,
        configured_workspace_mode="shared_scoped",
        project_root=str(project_root),
        is_git_repo=False,
        max_concurrent_children=4,
        concurrency_source="hermes_default",
        scaling_mode="flat",
        tier_count=1,
        lead_count=0,
        workers_per_lead=0,
        depth=0,
        max_swarm_depth=2,
        max_total_packets=16,
        packet_timeout_s=120,
        prefix_sha256="abc123",
        budget_directive="stable",
    )
    # Use store's returned run_id (create_run generates a unique id).
    return created_id


class _OsNameProxy:
    """Thin read-only proxy over os overriding only .name without mutating global os.name."""

    def __init__(self, real_os: Any, name: str) -> None:
        self._real = real_os
        self.name = name

    def __getattr__(self, item: str) -> Any:
        return getattr(self._real, item)


def _patch_symlinked_paths(monkeypatch: pytest.MonkeyPatch, fake_symlinks: set[Path]) -> None:
    """Simulate specific paths being symlinks while keeping all other segments real."""
    targets = {os.path.normcase(os.path.normpath(str(p))) for p in fake_symlinks}
    real_path_is_symlink = Path.is_symlink
    real_os_islink = os.path.islink

    def _matches(p: Any) -> bool:
        try:
            key = os.path.normcase(os.path.normpath(os.fspath(p)))
        except TypeError:
            return False
        return key in targets

    def _fake_path_is_symlink(self: Path) -> bool:
        if _matches(self):
            return True
        return real_path_is_symlink(self)

    def _fake_os_islink(path: Any) -> bool:
        if _matches(path):
            return True
        return real_os_islink(path)

    monkeypatch.setattr(Path, "is_symlink", _fake_path_is_symlink)
    monkeypatch.setattr(os.path, "islink", _fake_os_islink)


# ---------------------------------------------------------------------------
# 1. macOS /var -> /private/var symlinked ancestor containment parity
# ---------------------------------------------------------------------------


def test_symlinked_ancestor_outside_project_root_allowed_across_all_validators(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Simulate macOS /var -> /private/var: ancestor symlink must not trigger false rejection."""
    fake_ancestor = tmp_path / "var"
    project_root = fake_ancestor / "folders" / "ws"
    (project_root / "src").mkdir(parents=True)
    app_file = project_root / "src" / "app.py"
    app_file.write_text("VALUE = 1\n", encoding="utf-8")
    data_json = project_root / "report.json"
    data_json.write_text('{"ok": true}\n', encoding="utf-8")

    swarm_dir = project_root / ".swarm"
    swarm_dir.mkdir(parents=True)
    landmines = swarm_dir / "LANDMINES.md"
    landmines.write_text("- Do not break API compatibility.\n", encoding="utf-8")

    _patch_symlinked_paths(monkeypatch, {fake_ancestor})
    assert fake_ancestor.is_symlink() is True
    assert project_root.is_symlink() is False

    # (a) swarm_workspace.check_write_scope
    allowed, reason = swarm_workspace.check_write_scope(
        "src/app.py",
        project_root=project_root,
        owned_paths=["src/"],
        read_only_paths=["docs/"],
    )
    assert allowed is True, reason

    allowed_abs, reason_abs = swarm_workspace.check_write_scope(
        str(app_file),
        project_root=project_root,
        owned_paths=["src/"],
    )
    assert allowed_abs is True, reason_abs

    # (b) swarm_workspace.restore_non_git_backup
    run_id = "run-ancestor-ok"
    saved = swarm_workspace.backup_non_git_files(project_root, run_id, ["src/app.py"])
    assert saved == ["src/app.py"]
    app_file.write_text("VALUE = 2\n", encoding="utf-8")
    ok_restore, msg_restore = swarm_workspace.restore_non_git_backup(project_root, run_id)
    assert ok_restore is True, msg_restore
    assert app_file.read_text(encoding="utf-8") == "VALUE = 1\n"

    # (c) swarm_workspace.integrate_non_git_copy (isolated_copy + apply=True)
    lease = swarm_workspace.provision_non_git_workspace(
        project_root,
        run_id,
        "w1",
        mode="isolated_copy",
        owned_paths=["src/app.py"],
    )
    (lease.workspace_path / "src" / "app.py").write_text("VALUE = 3\n", encoding="utf-8")
    integrated = swarm_workspace.integrate_non_git_copy(project_root, lease, apply=True)
    assert integrated["clean"] is True
    assert integrated["applied"] == ["src/app.py"]
    assert app_file.read_text(encoding="utf-8") == "VALUE = 3\n"

    # (d) swarm_oracles path validator + artifact integrity
    resolved_oracle = swarm_oracles._safe_resolve_under_root(project_root, "report.json")
    assert resolved_oracle == data_json.resolve()
    oracle_res = swarm_oracles.check_artifact_integrity(project_root, ["report.json"])
    assert oracle_res["ok"] is True, oracle_res

    # (e) swarm_retro.read_landmines_context
    lm_ctx = swarm_retro.read_landmines_context(project_root)
    assert "Do not break API compatibility." in lm_ctx

    # (f) dashboard/plugin_api.py /artifact & _standalone_undo
    dash_mod = _load_dashboard_module()
    db_path = tmp_path / "dash_state" / "swarm.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    db_run_id = _seed_store_run(db_path, project_root)

    art_dir = project_root / ".swarm" / "artifacts" / db_run_id
    art_dir.mkdir(parents=True, exist_ok=True)
    (art_dir / "HANDOVER.md").write_text("# Handover\nAll green.\n", encoding="utf-8")

    art_resp = dash_mod._read_artifact_from_db(db_path, run_id=db_run_id, kind="handover")
    assert art_resp["ok"] is True
    assert "All green." in art_resp["content"]

    app_file.write_text("VALUE = 10\n", encoding="utf-8")
    swarm_workspace.backup_non_git_files(project_root, db_run_id, ["src/app.py"], reset=True)
    app_file.write_text("VALUE = 99\n", encoding="utf-8")

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute("SELECT * FROM runs WHERE run_id=?", (db_run_id,)).fetchone()
    finally:
        conn.close()
    assert row is not None
    ok_undo, msg_undo = dash_mod._standalone_undo(row, db_run_id)
    assert ok_undo is True, msg_undo
    assert app_file.read_text(encoding="utf-8") == "VALUE = 10\n"


def test_symlink_inside_project_root_still_rejected_across_all_validators(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Simulated macOS ancestor symlink must NOT weaken rejection of interior symlinks."""
    fake_ancestor = tmp_path / "var"
    project_root = fake_ancestor / "folders" / "ws"
    (project_root / "src").mkdir(parents=True)
    interior_file = project_root / "src" / "link.py"
    interior_file.write_text("SECRET = 1\n", encoding="utf-8")
    oracle_file = project_root / "evil.json"
    oracle_file.write_text('{"x": 1}\n', encoding="utf-8")

    swarm_dir = project_root / ".swarm"
    swarm_dir.mkdir(parents=True)
    landmines = swarm_dir / "LANDMINES.md"
    landmines.write_text("- injected\n", encoding="utf-8")

    run_id = "run-interior-sym"
    backup_dir = swarm_dir / "backups" / run_id
    backup_dir.mkdir(parents=True)
    backup_file = backup_dir / "src" / "link.py"
    backup_file.parent.mkdir(parents=True)
    backup_file.write_text("OLD = 0\n", encoding="utf-8")
    (backup_dir / "_backup_manifest.json").write_text(
        json.dumps({"saved": ["src/link.py"], "created": []}),
        encoding="utf-8",
    )

    art_dir = swarm_dir / "artifacts" / run_id
    art_dir.mkdir(parents=True)
    handover_file = art_dir / "HANDOVER.md"
    handover_file.write_text("# Handover\n", encoding="utf-8")

    ws_copy = swarm_dir / "workspaces" / run_id / "w1"
    (ws_copy / "src").mkdir(parents=True)
    ws_link_file = ws_copy / "src" / "link.py"
    ws_link_file.write_text("NEW = 2\n", encoding="utf-8")

    # Mark both ancestor (allowed) and interior entries (must be rejected) as symlinks.
    _patch_symlinked_paths(
        monkeypatch,
        {fake_ancestor, interior_file, oracle_file, landmines, handover_file, ws_link_file},
    )

    # (a) swarm_workspace._validate_contained_path rejects interior symlink
    with pytest.raises(swarm_workspace.WorkspaceError):
        swarm_workspace._validate_contained_path(project_root, "src/link.py")

    # (b) swarm_workspace.restore_non_git_backup rejects interior symlink in manifest
    ok_restore, msg_restore = swarm_workspace.restore_non_git_backup(project_root, run_id)
    assert ok_restore is False
    assert "symlink" in msg_restore.lower() or "unsafe" in msg_restore.lower()

    # (c) swarm_workspace.integrate_non_git_copy skips symlinked source and rejects symlinked dest
    lease_sym_src = swarm_workspace.WorkspaceLease(
        mode="isolated_copy",
        run_id=run_id,
        worker_id="w1",
        workspace_path=ws_copy,
        owned_paths=("src/link.py",),
        pre_manifest={"src/link.py": "0" * 64},
    )
    res_sym_src = swarm_workspace.integrate_non_git_copy(project_root, lease_sym_src, apply=True)
    assert res_sym_src["clean"] is False
    assert res_sym_src["applied"] == []
    assert interior_file.read_text(encoding="utf-8") == "SECRET = 1\n"

    # Also verify a real modified file in isolated_copy cannot overwrite an interior symlink dest.
    real_ws_dir = swarm_dir / "workspaces" / run_id / "w2"
    (real_ws_dir / "src").mkdir(parents=True)
    (real_ws_dir / "src" / "link.py").write_text("OVERWRITE = 9\n", encoding="utf-8")
    lease_sym_dst = swarm_workspace.WorkspaceLease(
        mode="isolated_copy",
        run_id=run_id,
        worker_id="w2",
        workspace_path=real_ws_dir,
        owned_paths=("src/link.py",),
        pre_manifest={},
    )
    with pytest.raises(swarm_workspace.WorkspaceError):
        swarm_workspace.integrate_non_git_copy(project_root, lease_sym_dst, apply=True)

    # (d) swarm_oracles rejects interior symlink
    assert swarm_oracles._safe_resolve_under_root(project_root, "evil.json") is None
    oracle_res = swarm_oracles.check_artifact_integrity(project_root, ["evil.json"])
    assert oracle_res["ok"] is False
    assert oracle_res["findings"][0]["code"] == "path_escape"

    # (e) swarm_retro rejects interior symlinked LANDMINES.md
    assert swarm_retro.read_landmines_context(project_root) == ""

    # (f) dashboard/plugin_api.py rejects interior symlinked artifact and backup target
    dash_mod = _load_dashboard_module()
    db_path = tmp_path / "dash_state_bad" / "swarm.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    db_run_id = _seed_store_run(db_path, project_root)
    db_art_dir = swarm_dir / "artifacts" / db_run_id
    db_art_dir.mkdir(parents=True, exist_ok=True)
    db_handover = db_art_dir / "HANDOVER.md"
    db_handover.write_text("# Handover\n", encoding="utf-8")
    _patch_symlinked_paths(
        monkeypatch,
        {fake_ancestor, interior_file, db_handover},
    )

    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc_info:
        dash_mod._read_artifact_from_db(db_path, run_id=db_run_id, kind="handover")
    assert exc_info.value.status_code == 404

    db_backup_dir = swarm_dir / "backups" / db_run_id
    db_backup_dir.mkdir(parents=True, exist_ok=True)
    (db_backup_dir / "src").mkdir(parents=True, exist_ok=True)
    (db_backup_dir / "src" / "link.py").write_text("OLD = 0\n", encoding="utf-8")
    (db_backup_dir / "_backup_manifest.json").write_text(
        json.dumps({"saved": ["src/link.py"], "created": []}),
        encoding="utf-8",
    )
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute("SELECT * FROM runs WHERE run_id=?", (db_run_id,)).fetchone()
    finally:
        conn.close()
    assert row is not None
    ok_undo, msg_undo = dash_mod._standalone_undo(row, db_run_id)
    assert ok_undo is False
    assert "symlink" in msg_undo.lower() or "unsafe" in msg_undo.lower()


# ---------------------------------------------------------------------------
# 2. Python 3.11 compatibility AST sentinel
# ---------------------------------------------------------------------------

_PY312_PLUS_IMPORTS: dict[str, set[str]] = {
    "itertools": {"batched"},
    "sys": {"monitoring"},
    "os": {"listdrives", "listvolumes", "listmounts"},
    "os.path": {"isjunction"},
}

_PY312_PLUS_ATTRS: dict[str, set[str]] = {
    "itertools": {"batched"},
    "sys": {"monitoring"},
    "os": {"listdrives", "listvolumes", "listmounts"},
    "path": {"isjunction"},
}

# Method names added strictly in Python 3.12+ / 3.13+ / 3.14+ on Path (not os.walk / ast.walk).
_PY312_PLUS_PATH_METHODS: frozenset[str] = frozenset(
    {"is_junction", "from_uri", "full_match", "copy_into", "move_into"}
)


def _find_py312_plus_issues(source: str, filename: str) -> list[str]:
    tree = ast.parse(source, filename=filename, feature_version=(3, 11))
    issues: list[str] = []
    for node in ast.walk(tree):
        # PEP 695 type statement & generic syntax (3.12+)
        type_alias_cls = getattr(ast, "TypeAlias", None)
        if type_alias_cls is not None and isinstance(node, type_alias_cls):
            issues.append(f"{filename}:{node.lineno}: PEP 695 type alias requires Python 3.12+")
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if getattr(node, "type_params", None):
                issues.append(f"{filename}:{node.lineno}: PEP 695 type params require Python 3.12+")
        if isinstance(node, ast.ImportFrom) and node.module in _PY312_PLUS_IMPORTS:
            banned = _PY312_PLUS_IMPORTS[node.module]
            for alias in node.names:
                if alias.name in banned:
                    issues.append(
                        f"{filename}:{node.lineno}: {node.module}.{alias.name} requires Python 3.12+"
                    )
        if isinstance(node, ast.Attribute):
            # os.path.isjunction direct access (must use getattr(os.path, "isjunction", None))
            if isinstance(node.value, ast.Attribute) and node.value.attr == "path":
                if node.attr == "isjunction":
                    issues.append(
                        f"{filename}:{node.lineno}: direct os.path.isjunction requires Python 3.12+ (use getattr)"
                    )
            if isinstance(node.value, ast.Name):
                banned = _PY312_PLUS_ATTRS.get(node.value.id)
                if banned and node.attr in banned:
                    issues.append(
                        f"{filename}:{node.lineno}: {node.value.id}.{node.attr} requires Python 3.12+"
                    )
            # Path.walk (3.12+) — exclude os.walk and ast.walk
            if node.attr == "walk":
                owner = node.value.id if isinstance(node.value, ast.Name) else ""
                if owner not in {"os", "ast"}:
                    issues.append(
                        f"{filename}:{node.lineno}: {ast.unparse(node)} may use Path.walk (Python 3.12+)"
                    )
            if node.attr in _PY312_PLUS_PATH_METHODS:
                issues.append(
                    f"{filename}:{node.lineno}: {ast.unparse(node)} requires Python 3.12+"
                )
    return issues


def test_python_311_ast_and_stdlib_compatibility() -> None:
    files = _runtime_and_script_files()
    assert files, "expected runtime and script Python files"
    all_issues: list[str] = []
    for path in files:
        rel = path.relative_to(REPO_ROOT).as_posix()
        src = path.read_text(encoding="utf-8")
        all_issues.extend(_find_py312_plus_issues(src, rel))
    assert not all_issues, "Python 3.12+ usage detected:\n" + "\n".join(all_issues)


def test_python_311_sentinel_allows_datetime_utc_and_catches_312_apis() -> None:
    # datetime.UTC IS valid in Python 3.11+ and must NOT be falsely rejected.
    ok_src = "from datetime import UTC, datetime\nnow = datetime.now(UTC)\n"
    assert _find_py312_plus_issues(ok_src, "ok.py") == []

    bad_src = (
        "from itertools import batched\n"
        "import sys, os\n"
        "m = sys.monitoring\n"
        "d = os.listdrives()\n"
        "j = os.path.isjunction('x')\n"
        "for r in p.walk(): pass\n"
    )
    found = _find_py312_plus_issues(bad_src, "bad.py")
    assert any("itertools.batched" in msg for msg in found)
    assert any("sys.monitoring" in msg for msg in found)
    assert any("os.listdrives" in msg for msg in found)
    assert any("os.path.isjunction" in msg for msg in found)
    assert any("Path.walk" in msg for msg in found)


# ---------------------------------------------------------------------------
# 3. Cross-OS UTF-8 encoding & subprocess discipline sentinel
# ---------------------------------------------------------------------------

# No subprocess timeout exceptions permitted in runtime or maintenance scripts.
_SUBPROCESS_TIMEOUT_EXCEPTIONS: dict[tuple[str, str], str] = {}

_BINARY_SKIP_OPEN_RECEIVERS: frozenset[str] = frozenset({"zf", "zipfile", "tar", "tarfile", "gzip", "urllib"})


def _find_encoding_issues(source: str, filename: str) -> list[str]:
    tree = ast.parse(source, filename=filename)
    issues: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name) and func.id == "open":
            mode = ""
            if len(node.args) >= 2 and isinstance(node.args[1], ast.Constant) and isinstance(node.args[1].value, str):
                mode = node.args[1].value
            for kw in node.keywords:
                if kw.arg == "mode" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                    mode = kw.value.value
            if "b" not in mode and not any(kw.arg == "encoding" for kw in node.keywords):
                issues.append(f"{filename}:{node.lineno}: open(..., mode={mode!r}) missing encoding=")
        elif isinstance(func, ast.Attribute) and func.attr == "open":
            if isinstance(func.value, ast.Name) and func.value.id in _BINARY_SKIP_OPEN_RECEIVERS:
                continue
            mode = ""
            if len(node.args) >= 1 and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                mode = node.args[0].value
            for kw in node.keywords:
                if kw.arg == "mode" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                    mode = kw.value.value
            if "b" not in mode and not any(kw.arg == "encoding" for kw in node.keywords):
                issues.append(f"{filename}:{node.lineno}: {ast.unparse(func)}(mode={mode!r}) missing encoding=")
        elif isinstance(func, ast.Attribute) and func.attr in {"read_text", "write_text"}:
            if not any(kw.arg == "encoding" for kw in node.keywords):
                issues.append(f"{filename}:{node.lineno}: .{func.attr}() missing encoding=")
    return issues


def _collect_dict_keys_in_scope(func_node: ast.AST) -> dict[str, set[str]]:
    """Collect literal dict keys and win32 subprocess helper dicts assigned in a function scope."""
    keys_by_var: dict[str, set[str]] = {}
    for node in ast.walk(func_node):
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            target_node = (
                node.targets[0]
                if isinstance(node, ast.Assign) and len(node.targets) == 1
                else (node.target if isinstance(node, ast.AnnAssign) else None)
            )
            if target_node is None:
                continue
            if isinstance(target_node, ast.Name):
                target_name = target_node.id
                if isinstance(node.value, ast.Dict):
                    bucket = keys_by_var.setdefault(target_name, set())
                    for k in node.value.keys:
                        if isinstance(k, ast.Constant) and isinstance(k.value, str):
                            bucket.add(k.value)
                elif node.value is not None and "win32_subprocess_kwargs" in ast.unparse(node.value):
                    keys_by_var.setdefault(target_name, set()).add("creationflags")
            elif (
                isinstance(target_node, ast.Subscript)
                and isinstance(target_node.value, ast.Name)
                and isinstance(target_node.slice, ast.Constant)
                and isinstance(target_node.slice.value, str)
            ):
                keys_by_var.setdefault(target_node.value.id, set()).add(target_node.slice.value)
    return keys_by_var


def _call_has_kwarg(call: ast.Call, kw_name: str, dict_keys: dict[str, set[str]]) -> bool:
    for kw in call.keywords:
        if kw.arg == kw_name:
            return True
        if kw.arg is None:
            if isinstance(kw.value, ast.Name) and kw_name in dict_keys.get(kw.value.id, set()):
                return True
            if kw_name == "creationflags" and "win32_subprocess_kwargs" in ast.unparse(kw.value):
                return True
    return False


def _find_subprocess_issues(source: str, filename: str) -> list[str]:
    tree = ast.parse(source, filename=filename)
    issues: list[str] = []

    def _inspect_scope(scope_node: ast.AST) -> None:
        dict_keys = _collect_dict_keys_in_scope(scope_node)
        for node in ast.walk(scope_node):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if not (
                isinstance(func, ast.Attribute)
                and isinstance(func.value, ast.Name)
                and func.value.id == "subprocess"
                and func.attr in {"run", "Popen", "check_output", "check_call"}
            ):
                continue
            call_src = ast.unparse(node)
            if func.attr == "Popen":
                # Popen itself does not accept timeout=; ensure enclosing scope uses communicate/wait with timeout=.
                has_bounded_wait = any(
                    isinstance(sub, ast.Call)
                    and isinstance(sub.func, ast.Attribute)
                    and sub.func.attr in {"communicate", "wait"}
                    and any(kw.arg == "timeout" for kw in sub.keywords)
                    for sub in ast.walk(scope_node)
                )
                if not has_bounded_wait:
                    issues.append(f"{filename}:{node.lineno}: subprocess.Popen missing bounded communicate/wait timeout=")
            elif not _call_has_kwarg(node, "timeout", dict_keys):
                exempt = any(
                    fname == filename and marker in call_src
                    for (fname, marker) in _SUBPROCESS_TIMEOUT_EXCEPTIONS
                )
                if not exempt:
                    issues.append(f"{filename}:{node.lineno}: subprocess.{func.attr} missing timeout=")
            if not _call_has_kwarg(node, "creationflags", dict_keys):
                issues.append(
                    f"{filename}:{node.lineno}: subprocess.{func.attr} missing Windows CREATE_NO_WINDOW hygiene"
                )

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            _inspect_scope(node)
    return issues


def test_utf8_encoding_explicit_across_runtime_and_scripts() -> None:
    issues: list[str] = []
    for path in _runtime_and_script_files():
        rel = path.relative_to(REPO_ROOT).as_posix()
        issues.extend(_find_encoding_issues(path.read_text(encoding="utf-8"), rel))
    assert not issues, "Missing explicit encoding= detected:\n" + "\n".join(issues)


def test_subprocess_timeout_and_win32_no_window_hygiene() -> None:
    issues: list[str] = []
    for path in _runtime_and_script_files():
        rel = path.relative_to(REPO_ROOT).as_posix()
        issues.extend(_find_subprocess_issues(path.read_text(encoding="utf-8"), rel))
    assert not issues, "Subprocess discipline issues detected:\n" + "\n".join(issues)


def test_encoding_and_subprocess_sentinels_catch_violations() -> None:
    enc_issues = _find_encoding_issues(
        "with open('a.txt', 'w') as f: pass\nt = p.read_text()\np.write_text('x')\n",
        "sample.py",
    )
    assert len(enc_issues) == 3

    sub_issues = _find_subprocess_issues(
        "import subprocess\ndef f():\n    subprocess.run(['git', 'status'])\n",
        "sample.py",
    )
    assert any("timeout=" in msg for msg in sub_issues)
    assert any("CREATE_NO_WINDOW" in msg for msg in sub_issues)


# ---------------------------------------------------------------------------
# 4. Case-insensitive vs POSIX path/rule parity (never mutates global os.name)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("sim_os", ["nt", "posix"])
def test_workspace_scope_rules_and_traversal_parity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sim_os: str
) -> None:
    real_os_name = os.name
    monkeypatch.setattr(swarm_workspace, "os", _OsNameProxy(os, sim_os))
    # Confirm global os.name was NEVER mutated.
    assert os.name == real_os_name

    project_root = tmp_path / "repo"
    (project_root / "src").mkdir(parents=True)
    (project_root / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")

    # Single '*' must never cross directory boundaries under either OS mode.
    assert swarm_workspace._path_matches_rule("src/app.py", "src/*.py") is True
    assert swarm_workspace._path_matches_rule("src/sub/app.py", "src/*.py") is False
    assert swarm_workspace._path_matches_rule("src/sub/app.py", "src/**/*.py") is True

    # Mixed-case matching follows OS semantics.
    expected_mixed = sim_os == "nt"
    assert swarm_workspace._path_matches_rule("Src/App.py", "src/app.py") is expected_mixed
    assert swarm_workspace._path_matches_rule("Src/App.py", "Src/App.py") is True

    # Traversal and dangerous prefixes are ALWAYS rejected.
    for bad in (
        "../outside.py",
        "src/../outside.py",
        "\\\\?\\C:\\windows\\system32\\cmd.exe",
        "src/app.py:hidden_stream",
        "",
    ):
        ok, _reason = swarm_workspace.check_write_scope(
            bad, project_root=project_root, owned_paths=["src/"]
        )
        assert ok is False, f"{sim_os}: expected reject for {bad!r}"

    # Protected .swarm/artifacts/ must always reject when allow_swarm_artifacts=False.
    ok_sw, _ = swarm_workspace.check_write_scope(
        ".swarm/artifacts/run1/out.md",
        project_root=project_root,
        allow_swarm_artifacts=False,
    )
    assert ok_sw is False

    # Mixed-case .SWARM/ must reject under Windows semantics.
    ok_sw_upper, _ = swarm_workspace.check_write_scope(
        ".SWARM/artifacts/run1/out.md",
        project_root=project_root,
        allow_swarm_artifacts=False,
    )
    if sim_os == "nt":
        assert ok_sw_upper is False

    # Mixed-case read_only_paths follows OS semantics (use non-existent target so host NTFS
    # Path.resolve() does not fold on-disk casing during the simulated posix assertion).
    ok_ro, _ = swarm_workspace.check_write_scope(
        "src/secret.py",
        project_root=project_root,
        owned_paths=["src/"],
        read_only_paths=["SRC/SECRET.PY"],
    )
    assert ok_ro is (not expected_mixed)


def test_swarm_verify_test_file_detection_case_and_traversal_parity() -> None:
    for test_path in (
        "TESTS/Test_App.PY",
        "tests/test_app.py",
        "tests/test_app.py.",
        "tests/test_app.py ",
        "src/__TESTS__/helper.js",
        "src/app.Test.TS",
        "tests/../src/app.py",
        "src/../tests/test_a.py",
    ):
        assert swarm_verify._is_test_file_path(test_path) is True, test_path

    for non_test in ("src/my_module.py", "docs/testing.md", "contest/app.py", "src/pytest_helper.py"):
        assert swarm_verify._is_test_file_path(non_test) is False, non_test

    # Mixed-case explicit authorization works cleanly.
    assert swarm_verify._rule_explicitly_authorizes_tests("TESTS/", "tests/test_app.py", posture="strict") is True
    assert swarm_verify._rule_explicitly_authorizes_tests("tests/", "TESTS/Test_App.PY", posture="strict") is True

    # Traversal and broad globs NEVER authorize test tampering.
    for bad_rule, target in (
        ("tests/../src/app.py", "src/app.py"),
        ("../tests/test_a.py", "tests/test_a.py"),
        ("*", "tests/test_a.py"),
        ("**", "tests/test_a.py"),
        ("src/*", "src/test_a.py"),
        ("tests/*", "tests/sub/test_a.py"),
    ):
        assert (
            swarm_verify._rule_explicitly_authorizes_tests(bad_rule, target, posture="strict")
            is False
        ), (bad_rule, target)

    assert (
        swarm_verify.is_protected_test_tamper("TESTS/Test_App.PY", ["src/"], "strict", "work")
        is not None
    )
    assert (
        swarm_verify.is_protected_test_tamper("TESTS/Test_App.PY", ["tests/"], "strict", "work")
        is None
    )
