"""Red-before-green tests for .gitattributes, check_tree_hygiene.py, and pre_push_gate.py."""

from __future__ import annotations

import ast
import importlib.util
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import ModuleType

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
GITATTRIBUTES_PATH = REPO_ROOT / ".gitattributes"
HYGIENE_SCRIPT = REPO_ROOT / "scripts" / "check_tree_hygiene.py"
PRE_PUSH_SCRIPT = REPO_ROOT / "scripts" / "pre_push_gate.py"

ZERO_SHA = "0" * 40
NOREPLY_NAME = "Test Bot"
NOREPLY_EMAIL = "12345+testuser@users.noreply.github.com"
PERSONAL_EMAIL = "developer@example.com"


def _load_module(path: Path, name: str) -> ModuleType:
    assert path.is_file(), f"missing script: {path}"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _run_py(script: Path, *args: str, cwd: Path | None = None, stdin_text: str | None = None) -> subprocess.CompletedProcess[str]:
    assert script.is_file(), f"missing script: {script}"
    return subprocess.run(
        [sys.executable, str(script), *args],
        cwd=str(cwd) if cwd is not None else None,
        input=stdin_text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def _git(repo: Path, *args: str, env_extra: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env.setdefault("GIT_AUTHOR_NAME", NOREPLY_NAME)
    env.setdefault("GIT_AUTHOR_EMAIL", NOREPLY_EMAIL)
    env.setdefault("GIT_COMMITTER_NAME", NOREPLY_NAME)
    env.setdefault("GIT_COMMITTER_EMAIL", NOREPLY_EMAIL)
    env["TZ"] = "UTC"
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )


def _init_git_repo(repo: Path, *, autocrlf: str = "false") -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "core.autocrlf", autocrlf)
    _git(repo, "config", "user.name", NOREPLY_NAME)
    _git(repo, "config", "user.email", NOREPLY_EMAIL)


def _write_lf(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.replace("\r\n", "\n").encode("utf-8"))


def _make_receipt(
    repo: Path,
    head_sha: str,
    *,
    overrides: dict[str, object] | None = None,
    age_hours: float = 0.5,
) -> Path:
    tree_sha = _git(repo, "rev-parse", f"{head_sha}^{{tree}}").stdout.strip()
    common_dir_raw = _git(repo, "rev-parse", "--git-common-dir").stdout.strip()
    common_dir = Path(common_dir_raw)
    if not common_dir.is_absolute():
        common_dir = (repo / common_dir).resolve()
    receipt_dir = common_dir / "local-ci-receipts"
    receipt_dir.mkdir(parents=True, exist_ok=True)
    created = (datetime.now(timezone.utc) - timedelta(hours=age_hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
    payload: dict[str, object] = {
        "version": 1,
        "head_sha": head_sha,
        "tree_sha": tree_sha,
        "tree_clean": True,
        "push_eligible": True,
        "created_utc": created,
        "matrix_mode": "full",
        "docker_backend": "ssh",
        "windows_passed": True,
        "docker_linux_passed": True,
        "linux_python_versions": ["3.11", "3.12", "3.13"],
        "gates": {
            "windows_311": "pass",
            "linux_311": "pass",
            "linux_312": "pass",
            "linux_313": "pass",
        },
        "unemulated_ci_targets": ["macos-latest", "remote-host-doctor"],
    }
    if overrides:
        payload.update(overrides)
    receipt_path = receipt_dir / f"{head_sha}.json"
    receipt_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return receipt_path


def _create_repo_with_origin_main(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    _write_lf(repo / "README.md", "# test\n")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "initial")
    base_sha = _git(repo, "rev-parse", "HEAD").stdout.strip()
    _git(repo, "update-ref", "refs/remotes/origin/main", base_sha)
    return repo, base_sha


# ---------------------------------------------------------------------------
# .gitattributes & Python 3.11 AST purity
# ---------------------------------------------------------------------------


def test_gitattributes_contains_required_rules_and_lf_eols() -> None:
    assert GITATTRIBUTES_PATH.is_file(), ".gitattributes must exist"
    raw = GITATTRIBUTES_PATH.read_bytes()
    assert b"\r" not in raw, ".gitattributes must use LF line endings"
    text = raw.decode("utf-8")
    assert "* text=auto eol=lf" in text
    for ext in ("*.py", "*.js", "*.mjs", "*.json", "*.yml", "*.yaml", "*.md", "*.sh", "*.toml", "*.txt", "*.css", "*.svg"):
        assert any(line.startswith(ext + " ") and "eol=lf" in line for line in text.splitlines()), (
            f"missing explicit LF rule for {ext}"
        )
    for ext in ("*.png", "*.jpg", "*.jpeg", "*.webp", "*.ico", "*.zip", "*.whl", "*.pdf", "*.tar", "*.gz"):
        assert any(line.startswith(ext + " ") and "binary" in line for line in text.splitlines()), (
            f"missing binary rule for {ext}"
        )


def test_scripts_parse_under_python_311_ast() -> None:
    for script in (HYGIENE_SCRIPT, PRE_PUSH_SCRIPT):
        assert script.is_file(), f"missing script: {script}"
        source = script.read_text(encoding="utf-8")
        ast.parse(source, filename=script.name, feature_version=(3, 11))


# ---------------------------------------------------------------------------
# scripts/check_tree_hygiene.py
# ---------------------------------------------------------------------------


def test_hygiene_clean_archive_mode_passes(tmp_path: Path) -> None:
    _write_lf(tmp_path / "README.md", "# clean\n")
    _write_lf(tmp_path / "mod.py", "def ok() -> int:\n    return 1\n")
    _write_lf(tmp_path / "tests" / "test_ok.py", "import os\ndef test_ok():\n    assert os.name in ('nt', 'posix')\n")
    # Ignored local directories must not fail archive mode.
    (tmp_path / ".venv" / "bad.py").parent.mkdir(parents=True)
    (tmp_path / ".venv" / "bad.py").write_bytes(b"def broken(:\r\n")
    (tmp_path / ".swarm").mkdir()
    (tmp_path / ".swarm" / "state.txt").write_bytes(b"a\r\nb\r\n")

    res = _run_py(HYGIENE_SCRIPT, "--root", str(tmp_path))
    assert res.returncode == 0, res.stdout + res.stderr


def test_hygiene_missing_root_exits_2(tmp_path: Path) -> None:
    res = _run_py(HYGIENE_SCRIPT, "--root", str(tmp_path / "does-not-exist"))
    assert res.returncode == 2


def test_hygiene_detects_crlf_and_mixed_eol_and_skips_binary(tmp_path: Path) -> None:
    (tmp_path / "crlf.py").write_bytes(b"x = 1\r\ny = 2\r\n")
    (tmp_path / "mixed.md").write_bytes(b"# title\r\nline\n")
    (tmp_path / "image.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\r\n")

    res = _run_py(HYGIENE_SCRIPT, "--root", str(tmp_path))
    assert res.returncode == 1
    out = res.stdout + res.stderr
    assert "crlf.py" in out
    assert "mixed.md" in out
    assert "image.png" not in out


def test_hygiene_detects_case_insensitive_collisions() -> None:
    mod = _load_module(HYGIENE_SCRIPT, "check_tree_hygiene_test_mod")
    hits = mod.find_case_collisions(["README.md", "readme.md", "src/App.py", "src/app.py", "Docs/a.md", "docs/b.md"])
    assert len(hits) >= 3
    joined = "\n".join(hits)
    assert "README.md" in joined and "readme.md" in joined
    assert "src/App.py" in joined and "src/app.py" in joined
    assert "Docs" in joined or "docs" in joined


def test_hygiene_detects_forbidden_artifacts_and_tracked_dirs(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)
    _write_lf(tmp_path / ".hermes-package.json", "{}\n")
    _write_lf(tmp_path / "package.json", "{}\n")
    _write_lf(tmp_path / ".plugin-under-test.mjs", "export default {}\n")
    _write_lf(tmp_path / "sub" / "package.json", "{}\n")
    _write_lf(tmp_path / ".swarm" / "leak.txt", "oops\n")
    _write_lf(tmp_path / ".venv-test" / "leak.py", "x = 1\n")
    _git(tmp_path, "add", "-f", ".swarm/leak.txt", ".venv-test/leak.py", "package.json", "sub/package.json")

    res = _run_py(HYGIENE_SCRIPT, "--root", str(tmp_path))
    assert res.returncode == 1
    out = res.stdout + res.stderr
    assert ".hermes-package.json" in out
    assert "package.json" in out
    assert ".plugin-under-test.mjs" in out
    assert ".swarm/leak.txt" in out
    assert ".venv-test/leak.py" in out
    assert "sub/package.json" not in out


def test_hygiene_detects_py311_ast_syntax_error(tmp_path: Path) -> None:
    _write_lf(tmp_path / "scripts" / "pep695.py", "type MyAlias = int\n")
    res = _run_py(HYGIENE_SCRIPT, "--root", str(tmp_path))
    assert res.returncode == 1
    assert "pep695.py" in (res.stdout + res.stderr)


def test_hygiene_detects_global_os_name_and_sys_platform_mutations(tmp_path: Path) -> None:
    _write_lf(
        tmp_path / "tests" / "test_bad_mut.py",
        (
            "import os\n"
            "import sys\n"
            "from unittest.mock import patch\n"
            "def test_a(monkeypatch):\n"
            "    os.name = 'nt'\n"
            "    sys.platform = 'win32'\n"
            "    monkeypatch.setattr(os, 'name', 'nt')\n"
            "    monkeypatch.setattr(sys, 'platform', 'win32')\n"
            "    with patch('os.name', 'nt'):\n"
            "        pass\n"
            "    with patch.object(sys, 'platform', 'win32'):\n"
            "        pass\n"
        ),
    )
    _write_lf(
        tmp_path / "tests" / "test_safe.py",
        (
            "import os, sys\n"
            "from types import SimpleNamespace\n"
            "def test_ok(monkeypatch):\n"
            "    if os.name == 'nt' or sys.platform == 'win32':\n"
            "        assert True\n"
            "    fake_mod = SimpleNamespace()\n"
            "    monkeypatch.setattr(fake_mod, 'os', SimpleNamespace(name='nt'))\n"
        ),
    )
    res = _run_py(HYGIENE_SCRIPT, "--root", str(tmp_path))
    assert res.returncode == 1
    out = res.stdout + res.stderr
    assert "test_bad_mut.py" in out
    assert "os.name" in out
    assert "sys.platform" in out
    assert "test_safe.py" not in out


def test_hygiene_git_index_eol_and_stray_exec_bits(tmp_path: Path) -> None:
    _init_git_repo(tmp_path, autocrlf="false")
    # Put CRLF in index blob, then overwrite working tree with LF to prove index check fires.
    crlf_file = tmp_path / "blob_crlf.py"
    crlf_file.write_bytes(b"x = 1\r\n")
    _git(tmp_path, "add", "blob_crlf.py")
    _write_lf(crlf_file, "x = 1\n")

    # Stray 100755 on non-shebang .py, valid 100755 on shebang .py.
    non_shebang = tmp_path / "plain.py"
    _write_lf(non_shebang, "x = 2\n")
    _git(tmp_path, "add", "plain.py")
    _git(tmp_path, "update-index", "--chmod=+x", "plain.py")

    shebang = tmp_path / "cli.py"
    _write_lf(shebang, "#!/usr/bin/env python3\nprint('hi')\n")
    _git(tmp_path, "add", "cli.py")
    _git(tmp_path, "update-index", "--chmod=+x", "cli.py")

    res = _run_py(HYGIENE_SCRIPT, "--root", str(tmp_path))
    assert res.returncode == 1
    out = res.stdout + res.stderr
    assert "blob_crlf.py" in out
    assert "plain.py" in out
    assert "cli.py" not in out


# ---------------------------------------------------------------------------
# scripts/pre_push_gate.py
# ---------------------------------------------------------------------------


def test_pre_push_gate_standalone_valid_receipt_passes(tmp_path: Path) -> None:
    repo, head_sha = _create_repo_with_origin_main(tmp_path)
    _make_receipt(repo, head_sha)
    res = _run_py(PRE_PUSH_SCRIPT, "--ref", "HEAD", "--remote", "origin", cwd=repo)
    assert res.returncode == 0, res.stdout + res.stderr


def test_pre_push_gate_stdin_hook_mode_and_deletion(tmp_path: Path) -> None:
    repo, head_sha = _create_repo_with_origin_main(tmp_path)
    _make_receipt(repo, head_sha)
    stdin_ok = f"refs/heads/main {head_sha} refs/heads/main {ZERO_SHA}\n"
    res = _run_py(PRE_PUSH_SCRIPT, "origin", "https://example.invalid/repo.git", cwd=repo, stdin_text=stdin_ok)
    assert res.returncode == 0, res.stdout + res.stderr

    # Ref deletion must be allowed without requiring a receipt.
    stdin_del = f"(delete) {ZERO_SHA} refs/heads/old-branch {head_sha}\n"
    res_del = _run_py(PRE_PUSH_SCRIPT, "origin", "https://example.invalid/repo.git", cwd=repo, stdin_text=stdin_del)
    assert res_del.returncode == 0, res_del.stdout + res_del.stderr


@pytest.mark.parametrize(
    ("label", "overrides", "age_hours"),
    [
        ("wrong_version", {"version": 2}, 0.5),
        ("bool_version", {"version": True}, 0.5),
        ("wrong_head_sha", {"head_sha": "a" * 40}, 0.5),
        ("wrong_tree_sha", {"tree_sha": "b" * 40}, 0.5),
        ("dirty_tree", {"tree_clean": False}, 0.5),
        ("not_push_eligible", {"push_eligible": False}, 0.5),
        ("windows_failed", {"windows_passed": False}, 0.5),
        ("linux_failed", {"docker_linux_passed": False}, 0.5),
        ("missing_linux_311_version", {"linux_python_versions": ["3.12"]}, 0.5),
        ("missing_windows_311_gate", {"gates": {"linux_311": "pass"}}, 0.5),
        ("failed_linux_311_gate", {"gates": {"windows_311": "pass", "linux_311": "fail"}}, 0.5),
        ("docker_backend_none", {"docker_backend": "none"}, 0.5),
        ("failed_linux_312_gate", {"gates": {"windows_311": "pass", "linux_311": "pass", "linux_312": "fail"}}, 0.5),
        ("unknown_gate_status", {"gates": {"windows_311": "pass", "linux_311": "pass", "linux_313": "pending"}}, 0.5),
        ("expired_receipt", None, 25.0),
        ("bad_created_utc", {"created_utc": "not-a-timestamp"}, 0.5),
    ],
)
def test_pre_push_gate_rejects_invalid_receipts(
    tmp_path: Path,
    label: str,
    overrides: dict[str, object] | None,
    age_hours: float,
) -> None:
    repo, head_sha = _create_repo_with_origin_main(tmp_path)
    _make_receipt(repo, head_sha, overrides=overrides, age_hours=age_hours)
    res = _run_py(PRE_PUSH_SCRIPT, "--ref", "HEAD", "--remote", "origin", cwd=repo)
    assert res.returncode == 1, f"{label} should fail closed: {res.stdout} {res.stderr}"


def test_pre_push_gate_missing_receipt_fails_closed(tmp_path: Path) -> None:
    repo, _ = _create_repo_with_origin_main(tmp_path)
    res = _run_py(PRE_PUSH_SCRIPT, "--ref", "HEAD", "--remote", "origin", cwd=repo)
    assert res.returncode == 1


def test_pre_push_gate_tag_after_green_ci(tmp_path: Path) -> None:
    repo, base_sha = _create_repo_with_origin_main(tmp_path)
    # Tag pointing to commit already on origin/main (annotated tag).
    _git(repo, "tag", "-a", "v1.0.0", base_sha, "-m", "release v1.0.0")
    tag_good_sha = _git(repo, "rev-parse", "refs/tags/v1.0.0").stdout.strip()
    _make_receipt(repo, base_sha)

    res_good = _run_py(
        PRE_PUSH_SCRIPT,
        cwd=repo,
        stdin_text=f"refs/tags/v1.0.0 {tag_good_sha} refs/tags/v1.0.0 {ZERO_SHA}\n",
    )
    assert res_good.returncode == 0, res_good.stdout + res_good.stderr

    # New commit NOT yet on origin/main.
    _write_lf(repo / "new.txt", "ahead\n")
    _git(repo, "add", "new.txt")
    _git(repo, "commit", "-m", "ahead of origin main")
    ahead_sha = _git(repo, "rev-parse", "HEAD").stdout.strip()
    _git(repo, "tag", "-a", "v1.0.1", ahead_sha, "-m", "release v1.0.1")
    tag_bad_sha = _git(repo, "rev-parse", "refs/tags/v1.0.1").stdout.strip()
    _make_receipt(repo, ahead_sha)

    res_bad = _run_py(
        PRE_PUSH_SCRIPT,
        cwd=repo,
        stdin_text=f"refs/tags/v1.0.1 {tag_bad_sha} refs/tags/v1.0.1 {ZERO_SHA}\n",
    )
    assert res_bad.returncode == 1
    assert "origin/main" in (res_bad.stdout + res_bad.stderr)


def test_pre_push_gate_blocks_non_noreply_author_and_committer(tmp_path: Path) -> None:
    repo, base_sha = _create_repo_with_origin_main(tmp_path)
    _write_lf(repo / "a.txt", "a\n")
    _git(repo, "add", "a.txt")
    _git(repo, "commit", "-m", "bad author", env_extra={"GIT_AUTHOR_EMAIL": PERSONAL_EMAIL})
    head_sha = _git(repo, "rev-parse", "HEAD").stdout.strip()
    _make_receipt(repo, head_sha)

    res_author = _run_py(
        PRE_PUSH_SCRIPT,
        cwd=repo,
        stdin_text=f"refs/heads/main {head_sha} refs/heads/main {base_sha}\n",
    )
    assert res_author.returncode == 1
    assert "noreply" in (res_author.stdout + res_author.stderr).lower()

    _git(repo, "reset", "--hard", base_sha)
    _write_lf(repo / "b.txt", "b\n")
    _git(repo, "add", "b.txt")
    _git(repo, "commit", "-m", "bad committer", env_extra={"GIT_COMMITTER_EMAIL": PERSONAL_EMAIL})
    head_sha2 = _git(repo, "rev-parse", "HEAD").stdout.strip()
    _make_receipt(repo, head_sha2)

    res_committer = _run_py(
        PRE_PUSH_SCRIPT,
        cwd=repo,
        stdin_text=f"refs/heads/main {head_sha2} refs/heads/main {base_sha}\n",
    )
    assert res_committer.returncode == 1
    assert "noreply" in (res_committer.stdout + res_committer.stderr).lower()


def test_pre_push_gate_print_hook_snippet() -> None:
    res = _run_py(PRE_PUSH_SCRIPT, "--print-hook-snippet")
    assert res.returncode == 0
    assert "scripts/pre_push_gate.py" in res.stdout


def test_pre_push_gate_linked_worktree_uses_common_dir(tmp_path: Path) -> None:
    repo, head_sha = _create_repo_with_origin_main(tmp_path)
    wt = tmp_path / "wt"
    _git(repo, "worktree", "add", "--detach", str(wt), head_sha)
    _make_receipt(repo, head_sha)

    res = _run_py(PRE_PUSH_SCRIPT, "--ref", "HEAD", "--remote", "origin", cwd=wt)
    assert res.returncode == 0, res.stdout + res.stderr
