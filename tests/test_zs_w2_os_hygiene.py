"""Regression tests for Operation Zero-Slop W2-B: Windows, shell, encoding & OS hygiene."""
from __future__ import annotations

import ast
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import path_utils
from _oracles import builtins as oracle_builtins
from _oracles import obligation_auditor as oa
from _oracles import paired_eval
from _oracles import preflight as oracle_preflight
from _oracles import visual as oracle_visual
from _tools import scope_lifecycle
from _tools import submit as tools_submit


def _load_script(name: str):
    p = REPO_ROOT / "scripts" / name
    spec = importlib.util.spec_from_file_location(f"test_script_{p.stem.replace('-', '_')}", p)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_path_utils_lock2_helpers_contract(monkeypatch, tmp_path: Path) -> None:
    assert path_utils.resolve_hermes_home() == path_utils.hermes_home()

    kw = path_utils.subprocess_text_kwargs()
    assert kw["text"] is True
    assert kw["encoding"] == "utf-8"
    assert kw["errors"] == "replace"
    if os.name == "nt":
        assert kw.get("creationflags", 0) == getattr(subprocess, "CREATE_NO_WINDOW", 0)

    monkeypatch.setenv("GIT_DIR", str(tmp_path / "hijack.git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(tmp_path))
    monkeypatch.setenv("GIT_INDEX_FILE", str(tmp_path / "idx"))
    monkeypatch.setenv("GIT_COMMON_DIR", str(tmp_path / "common"))
    monkeypatch.setenv("GIT_PREFIX", "sub/")
    env = path_utils.scrubbed_git_env({"CUSTOM_KEY": "1"})
    for bad in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_PREFIX"):
        assert bad not in env
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["GIT_OPTIONAL_LOCKS"] == "0"
    assert env["CUSTOM_KEY"] == "1"

    prefix = path_utils.git_cmd_prefix()
    assert prefix[0] == "git"
    assert "core.quotepath=false" in prefix
    if os.name == "nt":
        assert "core.longpaths=true" in prefix


def test_safe_tempdir_rejects_repo_root_and_cwd(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hh"))
    monkeypatch.setenv("TMP", str(REPO_ROOT))
    monkeypatch.setenv("TEMP", str(REPO_ROOT))
    monkeypatch.setenv("TMPDIR", str(REPO_ROOT))
    td = path_utils.safe_tempdir("zs-w2b-")
    assert td.is_dir()
    assert not path_utils.is_within_root(td, REPO_ROOT, resolve_symlinks=True)


def test_pid_is_alive_self_and_invalid() -> None:
    assert path_utils.pid_is_alive(os.getpid()) is True
    assert path_utils.pid_is_alive(0) is False
    assert path_utils.pid_is_alive(-9) is False


def test_mklink_junction_creates_target(tmp_path: Path) -> None:
    src = tmp_path / "real dir"
    src.mkdir()
    marker = src / "ok.txt"
    marker.write_text("hello", encoding="utf-8")
    dst = tmp_path / "junc link"
    assert path_utils.mklink_junction(dst, src) is True
    assert (dst / "ok.txt").read_text(encoding="utf-8") == "hello"


def test_visual_git_base_copy_binary_and_empty_file(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)

    empty = repo / "empty.html"
    empty.write_bytes(b"")
    bin_f = repo / "img.bin"
    raw = b"\x89PNG\r\n\x1a\n\x00\xff\xfe"
    bin_f.write_bytes(raw)
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "baseline"], check=True)

    out_empty = oracle_visual._git_base_copy(str(repo), str(empty), tmp_path / "out_empty.html")
    assert out_empty["ok"] is True
    assert Path(out_empty["path"]).read_bytes() == b""

    out_bin = oracle_visual._git_base_copy(str(repo), str(bin_f), tmp_path / "out_bin.bin")
    assert out_bin["ok"] is True
    assert Path(out_bin["path"]).read_bytes() == raw


def test_preflight_refuses_empty_root_and_stale_check() -> None:
    res = oracle_preflight.run_preflight("")
    assert res["project_root"] == ""
    assert res["has_git"] is False
    assert res["commands"] == []
    assert oracle_preflight.manifest_fresh(res, "") is False


def test_paired_eval_and_builtins_and_submit_scrub_git_dir(monkeypatch, tmp_path: Path) -> None:
    real = tmp_path / "real"
    decoy = tmp_path / "decoy"
    real.mkdir()
    decoy.mkdir()
    for r, msg in ((real, "real"), (decoy, "decoy")):
        subprocess.run(["git", "-C", str(r), "init", "-q"], check=True)
        subprocess.run(["git", "-C", str(r), "config", "user.email", "t@example.com"], check=True)
        subprocess.run(["git", "-C", str(r), "config", "user.name", "Test"], check=True)
        (r / "f.txt").write_text(msg, encoding="utf-8")
        subprocess.run(["git", "-C", str(r), "add", "."], check=True)
        subprocess.run(["git", "-C", str(r), "commit", "-q", "-m", msg], check=True)
    real_sha = subprocess.check_output(["git", "-C", str(real), "rev-parse", "HEAD"], text=True, encoding="utf-8").strip()
    (real / "untracked_café.txt").write_text("hi", encoding="utf-8")

    monkeypatch.setenv("GIT_DIR", str(decoy / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(decoy))

    assert paired_eval._git_sha(str(real)) == real_sha
    assert any("untracked_caf" in p for p in tools_submit._parse_git_status_paths(str(real)))
    assert scope_lifecycle._git(["rev-parse", "HEAD"], str(real)).stdout.strip() == real_sha
    assert any("untracked_caf" in p for p in oracle_builtins.touched_paths(str(real)))


def test_obligation_auditor_sqlite_uri_uses_as_uri() -> None:
    src = (REPO_ROOT / "_oracles" / "obligation_auditor.py").read_text(encoding="utf-8")
    assert 'f"file:{state_path}?mode=ro"' not in src
    assert "state_path.resolve().as_uri()" in src


def test_scripts_run_cleanly_under_ascii_c_locale() -> None:
    env = {**os.environ, "PYTHONUTF8": "0", "PYTHONIOENCODING": "ascii", "LC_ALL": "C"}
    for script, extra in (
        ("verify_doc_truth.py", []),
        ("check_tool_namespaces.py", ["--help"]),
        ("bump_version.py", ["--check"]),
        ("dev-link.py", ["--help"]),
        ("rollback.py", ["--help"]),
        ("audit_score.py", ["--help"]),
    ):
        r = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / script), *extra],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
        )
        if script == "verify_doc_truth.py":
            # Mid-sprint edits legitimately drift the §2 LOC table until Phase 3 runs --write;
            # under LC_ALL=C / ascii the gate must never crash with a codec error.
            assert "Unicode" not in r.stderr and "Traceback" not in r.stderr, f"{script} crashed: {r.stderr}"
            assert r.returncode in (0, 1), f"{script} unexpected rc={r.returncode}: {r.stderr}"
        else:
            assert r.returncode == 0, f"{script} failed under LC_ALL=C: {r.stderr}"


def test_w2b_owned_files_have_no_text_subprocess_missing_encoding() -> None:
    owned = [
        "_oracles/obligation_auditor.py",
        "_oracles/builtins.py",
        "_oracles/paired_eval.py",
        "_oracles/visual.py",
        "_tools/scope_lifecycle.py",
        "_tools/submit.py",
        "scripts/verify_doc_truth.py",
        "scripts/dev-link.py",
        "scripts/rollback.py",
        "scripts/bench_swarm_speed.py",
    ]
    for rel in owned:
        src = (REPO_ROOT / rel).read_text(encoding="utf-8")
        tree = ast.parse(src, filename=rel)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            if not isinstance(node.func, ast.Attribute) or node.func.attr not in ("run", "Popen", "check_output", "check_call"):
                continue
            kws = {kw.arg: kw.value for kw in node.keywords if kw.arg is not None}
            has_star = any(kw.arg is None for kw in node.keywords)
            is_text = isinstance(kws.get("text"), ast.Constant) and kws["text"].value is True
            if is_text and not has_star:
                assert "encoding" in kws and "errors" in kws, f"{rel}:{node.lineno} missing encoding/errors"
