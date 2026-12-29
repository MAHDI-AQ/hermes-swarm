"""Unit tests for scripts/local_ci.py (Red-Before-Green, zero live Docker/SSH)."""

from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / "scripts" / "local_ci.py"

ALLOWED_SSH_HOST_SYNTHETIC = "ci-box.example"


def _load_local_ci():
    if not SCRIPT_PATH.is_file():
        raise AssertionError(f"missing {SCRIPT_PATH}")
    spec = importlib.util.spec_from_file_location("local_ci", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["local_ci"] = mod
    spec.loader.exec_module(mod)
    return mod


def _write_config(home: Path, payload: dict[str, Any]) -> Path:
    cfg = home / ".config" / "local-ci" / "config.json"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(json.dumps(payload), encoding="utf-8")
    return cfg


def _init_fake_git_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.name", "Test Bot"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.email", "test@example.invalid"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    (repo / "README.md").write_text("hello\n", encoding="utf-8")
    desktop_src = repo / "desktop-src"
    desktop_src.mkdir()
    (desktop_src / "build.mjs").write_text("// stub\n", encoding="utf-8")
    desktop = repo / "desktop"
    desktop.mkdir()
    (desktop / "plugin.js").write_text("export default 1;\n", encoding="utf-8")
    scripts_dir = repo / "scripts"
    scripts_dir.mkdir()
    (scripts_dir / "bump_version.py").write_text("print('ok')\n", encoding="utf-8")
    (scripts_dir / "verify_doc_truth.py").write_text("print('ok')\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
    return repo


# ---------------------------------------------------------------------------
# 1. Config & backend resolution precedence + forbid_local_docker guard
# ---------------------------------------------------------------------------


def test_config_resolution_cli_ssh_host_beats_env_and_config(tmp_path: Path):
    mod = _load_local_ci()
    cfg = _write_config(
        tmp_path,
        {
            "ssh_host": "cfg-host",
            "remote_cache_dir": "~/.cache/local-ci",
            "remote_docker_cpus": 6,
            "remote_docker_memory": "4g",
            "forbid_local_docker": True,
        },
    )
    res = mod.resolve_docker_backend(
        cli_ssh_host="cli-host",
        docker_local=False,
        force_local_docker=False,
        no_docker=False,
        env={"HERMES_CI_SSH_HOST": "env-host"},
        config_path=cfg,
    )
    assert res.backend == "ssh"
    assert res.ssh_host == "cli-host"
    assert res.cpus == 6
    assert res.memory == "4g"


def test_config_resolution_env_beats_config(tmp_path: Path):
    mod = _load_local_ci()
    cfg = _write_config(tmp_path, {"ssh_host": "cfg-host", "forbid_local_docker": True})
    res = mod.resolve_docker_backend(
        cli_ssh_host=None,
        docker_local=False,
        force_local_docker=False,
        no_docker=False,
        env={"HERMES_CI_SSH_HOST": "env-host"},
        config_path=cfg,
    )
    assert res.backend == "ssh"
    assert res.ssh_host == "env-host"


def test_config_resolution_uses_config_ssh_host(tmp_path: Path):
    mod = _load_local_ci()
    cfg = _write_config(tmp_path, {"ssh_host": "cfg-host", "forbid_local_docker": True})
    res = mod.resolve_docker_backend(
        cli_ssh_host=None,
        docker_local=False,
        force_local_docker=False,
        no_docker=False,
        env={},
        config_path=cfg,
    )
    assert res.backend == "ssh"
    assert res.ssh_host == "cfg-host"


def test_forbid_local_docker_refuses_docker_local_flag(tmp_path: Path):
    mod = _load_local_ci()
    cfg = _write_config(tmp_path, {"ssh_host": "cfg-host", "forbid_local_docker": True})
    with pytest.raises(mod.ConfigError, match="forbid_local_docker"):
        mod.resolve_docker_backend(
            cli_ssh_host=None,
            docker_local=True,
            force_local_docker=False,
            no_docker=False,
            env={},
            config_path=cfg,
        )


def test_forbid_local_docker_overridden_by_force_local_docker(tmp_path: Path):
    mod = _load_local_ci()
    cfg = _write_config(tmp_path, {"ssh_host": "cfg-host", "forbid_local_docker": True})
    res = mod.resolve_docker_backend(
        cli_ssh_host=None,
        docker_local=True,
        force_local_docker=True,
        no_docker=False,
        env={},
        config_path=cfg,
    )
    assert res.backend == "local"
    assert res.ssh_host is None


def test_missing_ssh_host_with_forbid_local_docker_fails_closed(tmp_path: Path):
    mod = _load_local_ci()
    cfg = _write_config(tmp_path, {"forbid_local_docker": True})
    with pytest.raises(mod.ConfigError, match="HERMES_CI_SSH_HOST|ssh_host"):
        mod.resolve_docker_backend(
            cli_ssh_host=None,
            docker_local=False,
            force_local_docker=False,
            no_docker=False,
            env={},
            config_path=cfg,
        )


def test_missing_config_falls_back_to_local_when_not_forbidden(tmp_path: Path):
    mod = _load_local_ci()
    missing = tmp_path / "does-not-exist" / "config.json"
    res = mod.resolve_docker_backend(
        cli_ssh_host=None,
        docker_local=False,
        force_local_docker=False,
        no_docker=False,
        env={},
        config_path=missing,
    )
    assert res.backend == "local"


def test_cli_missing_docker_exits_2(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    mod = _load_local_ci()
    repo = _init_fake_git_repo(tmp_path)
    cfg = _write_config(tmp_path, {"forbid_local_docker": True})
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("HERMES_CI_SSH_HOST", raising=False)
    monkeypatch.setattr(mod, "DEFAULT_CONFIG_PATH", cfg)
    rc = mod.main(["--repo", str(repo), "--matrix", "fast"])
    assert rc == 2
    err = capsys.readouterr().err
    assert "HERMES_CI_SSH_HOST" in err or "forbid_local_docker" in err


def test_cli_local_docker_unavailable_exits_2(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    mod = _load_local_ci()
    repo = _init_fake_git_repo(tmp_path)
    cfg = _write_config(tmp_path, {"forbid_local_docker": False})
    monkeypatch.setattr(mod, "DEFAULT_CONFIG_PATH", cfg)
    monkeypatch.setattr(mod.shutil, "which", lambda name: None if name == "docker" else f"/bin/{name}")
    rc = mod.main(["--repo", str(repo), "--docker-local"])
    assert rc == 2


# ---------------------------------------------------------------------------
# 2. SSH host option-injection & remote path safety
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_host",
    [
        "-oProxyCommand=id",
        "--help",
        "-V",
        "host;rm -rf /",
        "host$(id)",
        "host`id`",
        "user@host",
        "host with space",
        "",
        "a" * 129,
        "host/path",
        "host\nline",
    ],
)
def test_validate_ssh_host_rejects_injection_and_invalid(bad_host: str):
    mod = _load_local_ci()
    with pytest.raises(mod.ConfigError):
        mod.validate_ssh_host(bad_host)


@pytest.mark.parametrize("good_host", ["ci-box", "ci-box.example", "runner_01", "a", "build-host.01"])
def test_validate_ssh_host_accepts_safe_aliases(good_host: str):
    mod = _load_local_ci()
    assert mod.validate_ssh_host(good_host) == good_host


def test_remote_path_quoting_handles_tilde_safely():
    mod = _load_local_ci()
    assert mod.remote_shell_path("~/.cache/local-ci") == '"$HOME"/.cache/local-ci'
    quoted = mod.remote_shell_path("~/cache with space/runs/abc123")
    assert quoted.startswith('"$HOME"/')
    assert "'cache with space/runs/abc123'" in quoted
    with pytest.raises(mod.ConfigError):
        mod.remote_shell_path("~/../escape")


def test_cli_rejects_ssh_option_injection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    mod = _load_local_ci()
    repo = _init_fake_git_repo(tmp_path)
    cfg = _write_config(tmp_path, {"forbid_local_docker": True})
    monkeypatch.setattr(mod, "DEFAULT_CONFIG_PATH", cfg)
    # Equals-form reaches validate_ssh_host and returns exit code 2.
    rc = mod.main(["--repo", str(repo), "--ssh-host=-oProxyCommand=echo"])
    assert rc == 2
    # Space-form is also rejected with exit code 2 by argparse.
    with pytest.raises(SystemExit) as exc:
        mod.main(["--repo", str(repo), "--ssh-host", "-oProxyCommand=echo"])
    assert exc.value.code == 2


# ---------------------------------------------------------------------------
# 3. Receipt schema, push_eligible rules, and zero private hostname leak
# ---------------------------------------------------------------------------


def test_receipt_schema_and_zero_hostname_leak(tmp_path: Path):
    mod = _load_local_ci()
    secret_alias = "ultra-secret-ssh-alias-xyz"
    receipt = mod.build_receipt(
        head_sha="a" * 40,
        tree_sha="b" * 40,
        tree_clean=True,
        allow_dirty=False,
        no_docker=False,
        linux_only=False,
        windows_only=False,
        matrix_mode="full",
        docker_backend="ssh",
        windows_passed=True,
        docker_linux_passed=True,
        linux_python_versions=["3.11", "3.12", "3.13"],
        gates={"windows_311": "pass", "linux_311": "pass", "linux_312": "pass", "linux_313": "pass"},
    )
    required_keys = {
        "version",
        "head_sha",
        "tree_sha",
        "tree_clean",
        "push_eligible",
        "created_utc",
        "matrix_mode",
        "docker_backend",
        "windows_passed",
        "docker_linux_passed",
        "linux_python_versions",
        "gates",
        "unemulated_ci_targets",
    }
    assert required_keys.issubset(receipt.keys())
    assert receipt["version"] == 1
    assert receipt["push_eligible"] is True
    assert receipt["docker_backend"] == "ssh"
    assert receipt["created_utc"].endswith("Z")
    assert receipt["unemulated_ci_targets"] == ["macos-latest", "remote-host-doctor"]
    serialized = json.dumps(receipt)
    assert secret_alias not in serialized
    assert "ssh_host" not in serialized


@pytest.mark.parametrize(
    "kwargs",
    [
        {"tree_clean": False, "allow_dirty": True},
        {"tree_clean": True, "allow_dirty": True},
        {"no_docker": True},
        {"linux_only": True},
        {"windows_only": True},
        {"windows_passed": False},
        {"docker_linux_passed": False},
    ],
)
def test_push_eligible_false_on_incomplete_or_dirty_runs(kwargs: dict[str, Any]):
    mod = _load_local_ci()
    base = dict(
        head_sha="a" * 40,
        tree_sha="b" * 40,
        tree_clean=True,
        allow_dirty=False,
        no_docker=False,
        linux_only=False,
        windows_only=False,
        matrix_mode="full",
        docker_backend="ssh",
        windows_passed=True,
        docker_linux_passed=True,
        linux_python_versions=["3.11", "3.12", "3.13"],
        gates={"windows_311": "pass", "linux_311": "pass"},
    )
    base.update(kwargs)
    receipt = mod.build_receipt(**base)
    assert receipt["push_eligible"] is False


def test_receipt_written_under_git_common_dir(tmp_path: Path):
    mod = _load_local_ci()
    repo = _init_fake_git_repo(tmp_path)
    head_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    receipt = mod.build_receipt(
        head_sha=head_sha,
        tree_sha="c" * 40,
        tree_clean=True,
        allow_dirty=False,
        no_docker=False,
        linux_only=False,
        windows_only=False,
        matrix_mode="fast",
        docker_backend="ssh",
        windows_passed=True,
        docker_linux_passed=True,
        linux_python_versions=["3.11"],
        gates={"windows_311": "pass", "linux_311": "pass"},
    )
    out = mod.write_receipt(repo, receipt)
    assert out.name == f"{head_sha}.json"
    assert out.parent.name == "local-ci-receipts"
    assert out.is_file()
    loaded = json.loads(out.read_text(encoding="utf-8"))
    assert loaded["head_sha"] == head_sha
    assert loaded["push_eligible"] is True


def test_dirty_tree_refused_unless_allow_dirty(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    mod = _load_local_ci()
    repo = _init_fake_git_repo(tmp_path)
    (repo / "README.md").write_text("dirty\n", encoding="utf-8")
    cfg = _write_config(tmp_path, {"ssh_host": ALLOWED_SSH_HOST_SYNTHETIC, "forbid_local_docker": True})
    monkeypatch.setattr(mod, "DEFAULT_CONFIG_PATH", cfg)
    rc = mod.main(["--repo", str(repo), "--no-docker"])
    assert rc == 2


# ---------------------------------------------------------------------------
# 4. desktop/plugin.js SHA-256 parity (no git diff inside clean export)
# ---------------------------------------------------------------------------


def test_desktop_bundle_sha256_parity_pass(tmp_path: Path):
    mod = _load_local_ci()
    bundle = tmp_path / "desktop" / "plugin.js"
    bundle.parent.mkdir(parents=True)
    bundle.write_bytes(b"export default 42;\n")
    (tmp_path / "desktop-src").mkdir()
    (tmp_path / "desktop-src" / "build.mjs").write_text("// stub\n", encoding="utf-8")

    def fake_run(cmd, cwd, env=None):
        return subprocess.CompletedProcess(cmd, 0, stdout="built", stderr="")

    ok, detail = mod.check_desktop_bundle_parity(tmp_path, "node", fake_run)
    assert ok is True
    assert hashlib.sha256(b"export default 42;\n").hexdigest()[:12] in detail


def test_desktop_bundle_sha256_parity_fail_on_drift(tmp_path: Path):
    mod = _load_local_ci()
    bundle = tmp_path / "desktop" / "plugin.js"
    bundle.parent.mkdir(parents=True)
    bundle.write_bytes(b"export default 42;\n")
    (tmp_path / "desktop-src").mkdir()
    (tmp_path / "desktop-src" / "build.mjs").write_text("// stub\n", encoding="utf-8")

    def fake_run(cmd, cwd, env=None):
        bundle.write_bytes(b"export default 99;\n")
        return subprocess.CompletedProcess(cmd, 0, stdout="drifted", stderr="")

    ok, detail = mod.check_desktop_bundle_parity(tmp_path, "node", fake_run)
    assert ok is False
    assert "mismatch" in detail.lower()


# ---------------------------------------------------------------------------
# 5. Remote SSH Docker lane: flags, missing image, cleanup in finally
# ---------------------------------------------------------------------------


def test_remote_ssh_docker_runs_with_resource_caps_and_cleans_up_on_failure(tmp_path: Path):
    mod = _load_local_ci()
    repo = _init_fake_git_repo(tmp_path)
    recorded_cmds: list[list[str]] = []

    def fake_popen_archive(git_cmd, stdout):
        proc = MagicMock()
        proc.communicate = MagicMock(return_value=(b"", b""))
        proc.returncode = 0
        proc.wait = MagicMock(return_value=0)
        return proc

    def fake_run(cmd, **kwargs):
        recorded_cmds.append(list(cmd))
        joined = " ".join(cmd)
        if "docker image inspect" in joined:
            return subprocess.CompletedProcess(cmd, 0, stdout="[]", stderr="")
        if "docker run" in joined:
            # Simulate a failing pytest inside Linux 3.11 container.
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="pytest failed")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    backend = mod.DockerBackend(
        backend="ssh",
        ssh_host=ALLOWED_SSH_HOST_SYNTHETIC,
        remote_cache_dir="~/.cache/local-ci",
        cpus=6,
        memory="4g",
    )
    ok, gates, passed_versions = mod.run_remote_ssh_docker_lane(
        repo=repo,
        ref="HEAD",
        backend=backend,
        python_versions=["3.11"],
        build_images=False,
        run_id="testrun1234",
        runner=fake_run,
        archive_streamer=lambda repo_p, ref_s, ssh_cmd: 0,
    )
    assert ok is False
    assert gates["linux_311"] == "fail"
    assert passed_versions == []

    docker_run_cmds = [" ".join(c) for c in recorded_cmds if "docker run" in " ".join(c)]
    assert len(docker_run_cmds) == 1
    dcmd = docker_run_cmds[0]
    assert "--rm" in dcmd
    assert "--cpus 6" in dcmd
    assert "--memory 4g" in dcmd
    assert "--name local-ci-run-testrun1234" in dcmd
    assert "HERMES_DESKTOP_NODE_MODULES=/opt/desktop-deps/node_modules" in dcmd
    assert "PYTHONUTF8=1" in dcmd
    assert "PYTHONIOENCODING=utf-8" in dcmd
    assert "PYTHONDONTWRITEBYTECODE=1" in dcmd
    assert "local-ci-hermes-py:3.11" in dcmd

    # Cleanup MUST execute in finally even after container failure!
    cleanup_cmds = [" ".join(c) for c in recorded_cmds if "rm -rf" in " ".join(c) and "testrun1234" in " ".join(c)]
    assert len(cleanup_cmds) == 1

    # NEVER run global docker prune!
    for c in recorded_cmds:
        s = " ".join(c)
        assert "prune" not in s, f"forbidden docker prune command executed: {s}"


def test_remote_ssh_docker_cleanup_runs_when_image_inspect_fails(tmp_path: Path):
    mod = _load_local_ci()
    repo = _init_fake_git_repo(tmp_path)
    recorded_cmds: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        recorded_cmds.append(list(cmd))
        joined = " ".join(cmd)
        if "docker image inspect" in joined:
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="No such image")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    backend = mod.DockerBackend(
        backend="ssh",
        ssh_host=ALLOWED_SSH_HOST_SYNTHETIC,
        remote_cache_dir="~/.cache/local-ci",
        cpus=6,
        memory="4g",
    )
    ok, gates, passed_versions = mod.run_remote_ssh_docker_lane(
        repo=repo,
        ref="HEAD",
        backend=backend,
        python_versions=["3.11", "3.12"],
        build_images=False,
        run_id="missingimg99",
        runner=fake_run,
        archive_streamer=lambda repo_p, ref_s, ssh_cmd: 0,
    )
    assert ok is False
    assert gates["linux_311"] == "fail"
    assert gates["linux_312"] == "fail"
    assert passed_versions == []
    cleanup_cmds = [" ".join(c) for c in recorded_cmds if "rm -rf" in " ".join(c) and "missingimg99" in " ".join(c)]
    assert len(cleanup_cmds) == 1


def test_remote_ssh_docker_full_matrix_success_no_host_leak_in_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    mod = _load_local_ci()
    repo = _init_fake_git_repo(tmp_path)
    secret_host = "private-remote-host-99"
    cfg = _write_config(tmp_path, {"ssh_host": secret_host, "forbid_local_docker": True})
    monkeypatch.setattr(mod, "DEFAULT_CONFIG_PATH", cfg)
    monkeypatch.setattr(mod, "preflight_docker_backend", lambda _b: None)

    real_os = mod.os

    class _OsProxy:
        name = "nt"

        def __getattr__(self, attr: str):
            return getattr(real_os, attr)

    monkeypatch.setattr(mod, "os", _OsProxy())

    monkeypatch.setattr(
        mod,
        "run_native_lane",
        lambda **kw: (True, {"windows_311": "pass", "repo_tree_hygiene": "pass"}),
    )

    def fake_remote_lane(**kw):
        return (
            True,
            {"linux_311": "pass", "linux_312": "pass", "linux_313": "pass"},
            ["3.11", "3.12", "3.13"],
        )

    monkeypatch.setattr(mod, "run_remote_ssh_docker_lane", fake_remote_lane)
    json_out = tmp_path / "out" / "receipt.json"
    rc = mod.main(["--repo", str(repo), "--matrix", "full", "--json-out", str(json_out)])
    assert rc == 0
    assert json_out.is_file()
    raw = json_out.read_text(encoding="utf-8")
    assert secret_host not in raw
    data = json.loads(raw)
    assert data["push_eligible"] is True
    assert data["matrix_mode"] == "full"
    assert data["docker_backend"] == "ssh"
    assert data["linux_python_versions"] == ["3.11", "3.12", "3.13"]
    assert data["windows_passed"] is True
    assert data["docker_linux_passed"] is True


def test_cli_no_docker_and_allow_dirty_always_push_ineligible(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    mod = _load_local_ci()
    repo = _init_fake_git_repo(tmp_path)
    (repo / "README.md").write_text("dirty\n", encoding="utf-8")
    cfg = _write_config(tmp_path, {"ssh_host": ALLOWED_SSH_HOST_SYNTHETIC, "forbid_local_docker": True})
    monkeypatch.setattr(mod, "DEFAULT_CONFIG_PATH", cfg)
    monkeypatch.setattr(mod, "run_native_lane", lambda **kw: (True, {"windows_311": "pass"}))

    json_out = tmp_path / "diag.json"
    rc = mod.main(
        ["--repo", str(repo), "--no-docker", "--allow-dirty", "--json-out", str(json_out)]
    )
    assert rc == 0
    data = json.loads(json_out.read_text(encoding="utf-8"))
    assert data["tree_clean"] is False
    assert data["docker_backend"] == "none"
    assert data["push_eligible"] is False


def test_cli_dry_run_exits_zero_and_writes_no_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    mod = _load_local_ci()
    repo = _init_fake_git_repo(tmp_path)
    secret_host = "private-dryrun-host"
    cfg = _write_config(tmp_path, {"ssh_host": secret_host, "forbid_local_docker": True})
    monkeypatch.setattr(mod, "DEFAULT_CONFIG_PATH", cfg)
    rc = mod.main(["--repo", str(repo), "--matrix", "full", "--dry-run"])
    assert rc == 0
    receipts_dir = repo / ".git" / "local-ci-receipts"
    assert not receipts_dir.exists()


def test_cli_linux_only_and_windows_only_always_push_ineligible(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    mod = _load_local_ci()
    repo = _init_fake_git_repo(tmp_path)
    cfg = _write_config(tmp_path, {"ssh_host": ALLOWED_SSH_HOST_SYNTHETIC, "forbid_local_docker": True})
    monkeypatch.setattr(mod, "DEFAULT_CONFIG_PATH", cfg)
    monkeypatch.setattr(mod, "preflight_docker_backend", lambda _b: None)
    monkeypatch.setattr(
        mod,
        "run_native_lane",
        lambda **kw: (True, {"windows_311": "pass"}),
    )
    monkeypatch.setattr(
        mod,
        "run_remote_ssh_docker_lane",
        lambda **kw: (True, {"linux_311": "pass"}, ["3.11"]),
    )

    linux_out = tmp_path / "linux_only.json"
    assert mod.main(["--repo", str(repo), "--linux-only", "--json-out", str(linux_out)]) == 0
    assert json.loads(linux_out.read_text(encoding="utf-8"))["push_eligible"] is False

    win_out = tmp_path / "win_only.json"
    assert mod.main(["--repo", str(repo), "--windows-only", "--json-out", str(win_out)]) == 0
    win_data = json.loads(win_out.read_text(encoding="utf-8"))
    assert win_data["push_eligible"] is False
    assert win_data["docker_backend"] == "none"


def test_remote_ssh_docker_cleanup_runs_on_unexpected_exception(tmp_path: Path):
    mod = _load_local_ci()
    repo = _init_fake_git_repo(tmp_path)
    recorded_cmds: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        recorded_cmds.append(list(cmd))
        joined = " ".join(cmd)
        if "docker image inspect" in joined:
            return subprocess.CompletedProcess(cmd, 0, stdout="[]", stderr="")
        if "docker run" in joined:
            raise RuntimeError("ssh connection dropped")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    backend = mod.DockerBackend(
        backend="ssh",
        ssh_host=ALLOWED_SSH_HOST_SYNTHETIC,
        remote_cache_dir="~/.cache/local-ci",
        cpus=6,
        memory="4g",
    )
    with pytest.raises(RuntimeError, match="ssh connection dropped"):
        mod.run_remote_ssh_docker_lane(
            repo=repo,
            ref="HEAD",
            backend=backend,
            python_versions=["3.11"],
            build_images=False,
            run_id="dropconn777",
            runner=fake_run,
            archive_streamer=lambda repo_p, ref_s, ssh_cmd: 0,
        )
    cleanup_cmds = [" ".join(c) for c in recorded_cmds if "rm -rf" in " ".join(c) and "dropconn777" in " ".join(c)]
    assert len(cleanup_cmds) == 1


def test_remote_ssh_docker_build_images_never_runs_prune(tmp_path: Path):
    mod = _load_local_ci()
    repo = _init_fake_git_repo(tmp_path)
    recorded_cmds: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        recorded_cmds.append(list(cmd))
        joined = " ".join(cmd)
        if "docker image inspect" in joined:
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="missing")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    backend = mod.DockerBackend(
        backend="ssh",
        ssh_host=ALLOWED_SSH_HOST_SYNTHETIC,
        remote_cache_dir="~/.cache/local-ci",
        cpus=6,
        memory="4g",
    )
    ok, gates, passed = mod.run_remote_ssh_docker_lane(
        repo=repo,
        ref="HEAD",
        backend=backend,
        python_versions=["3.11"],
        build_images=True,
        run_id="buildimg42",
        runner=fake_run,
        archive_streamer=lambda repo_p, ref_s, ssh_cmd: 0,
    )
    assert ok is True
    assert gates["linux_311"] == "pass"
    assert passed == ["3.11"]
    assert any("docker build -t local-ci-hermes-py:3.11" in " ".join(c) for c in recorded_cmds)
    assert all("prune" not in " ".join(c) for c in recorded_cmds)


def test_export_git_archive_has_no_git_dir(tmp_path: Path):
    mod = _load_local_ci()
    repo = _init_fake_git_repo(tmp_path)
    dest = tmp_path / "export"
    mod.export_git_archive(repo, "HEAD", dest)
    assert (dest / "README.md").is_file()
    assert not (dest / ".git").exists()


def test_cli_dry_run_does_not_leak_private_ssh_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    mod = _load_local_ci()
    repo = _init_fake_git_repo(tmp_path)
    secret_host = "private-dryrun-leak-check"
    cfg = _write_config(tmp_path, {"ssh_host": secret_host, "forbid_local_docker": True})
    monkeypatch.setattr(mod, "DEFAULT_CONFIG_PATH", cfg)
    rc = mod.main(["--repo", str(repo), "--matrix", "full", "--dry-run"])
    assert rc == 0
    captured = capsys.readouterr()
    assert secret_host not in captured.out
    assert secret_host not in captured.err


def test_container_py311_ast_snippet_parses_cleanly():
    mod = _load_local_ci()
    snippet = mod._container_py311_ast_snippet()
    ast.parse(snippet, filename="<container-ast-check>", feature_version=(3, 11))


def test_script_is_python_311_ast_clean_and_pure_stdlib():
    assert SCRIPT_PATH.is_file()
    source = SCRIPT_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(SCRIPT_PATH), feature_version=(3, 11))
    stdlib = set(sys.stdlib_module_names) | {"__future__"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] in stdlib, f"non-stdlib import: {alias.name}"
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert node.module.split(".")[0] in stdlib, f"non-stdlib import: {node.module}"
