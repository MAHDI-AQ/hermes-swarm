#!/usr/bin/env python3
"""Local-first clean-export CI runner for hermes-swarm (pure stdlib, Python 3.11+).

Runs the repository verification gates against a clean ``git archive`` export
(zero ``.git`` inside the export) on:

1. The native host (Windows lane when executed on Windows).
2. Linux Docker containers (``local-ci-hermes-py:3.11``, ``3.12``, ``3.13``),
   preferring a remote Docker host over SSH (configured via ``--ssh-host``,
   ``HERMES_CI_SSH_HOST``, or ``$HOME/.config/local-ci/config.json``) so
   RAM-contentioned workstations avoid running local Docker workloads.

Writes a SHA-bound, privacy-clean receipt to::

    <git-common-dir>/local-ci-receipts/<head_sha>.json

No private SSH host alias, hostname, username, or remote path is ever stored
in the receipt JSON.

Exit codes:
    0  all requested gates passed (or ``--dry-run`` succeeded)
    1  one or more CI gates failed
    2  configuration, policy, or prerequisite error (fail-closed)
"""

from __future__ import annotations

import argparse
import ast
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
from typing import Any, Callable, Mapping, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG_PATH = Path.home() / ".config" / "local-ci" / "config.json"
DEFAULT_REMOTE_CACHE_DIR = "~/.cache/local-ci"
DEFAULT_REMOTE_DOCKER_CPUS = 6
DEFAULT_REMOTE_DOCKER_MEMORY = "4g"

IMAGE_REPO = "local-ci-hermes-py"
MATRIX_PYTHON_VERSIONS: dict[str, tuple[str, ...]] = {
    "fast": ("3.11",),
    "full": ("3.11", "3.12", "3.13"),
}
UNEMULATED_CI_TARGETS: tuple[str, ...] = ("macos-latest", "remote-host-doctor")
ALLOWED_GATE_STATUSES = frozenset({"pass", "fail", "skip"})
ALLOWED_BACKENDS = frozenset({"ssh", "local", "none"})
ALLOWED_MATRIX_MODES = frozenset({"fast", "full"})

SSH_HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
RUN_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{3,63}$")
MEMORY_RE = re.compile(r"^[1-9][0-9]*[bkmgBKMG]?$")
PY_VERSION_RE = re.compile(r"^\d+\.\d+$")

_AST_SKIP_DIRS = frozenset(
    {
        ".git",
        "tests",
        "docs",
        "__pycache__",
        ".pytest_cache",
        "node_modules",
        ".venv",
    }
)


class ConfigError(ValueError):
    """Fail-closed configuration, policy, or input validation error (exit 2)."""


@dataclass(frozen=True)
class DockerBackend:
    """Resolved Docker execution backend."""

    backend: str  # "ssh" | "local" | "none"
    ssh_host: str | None = None
    remote_cache_dir: str = DEFAULT_REMOTE_CACHE_DIR
    cpus: int | float = DEFAULT_REMOTE_DOCKER_CPUS
    memory: str = DEFAULT_REMOTE_DOCKER_MEMORY


def _win32_subprocess_kwargs() -> dict[str, Any]:
    if os.name == "nt":
        cf = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        if cf:
            return {"creationflags": cf}
    return {}


def _run_cmd(
    cmd: Sequence[str],
    *,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
    timeout: int = 1800,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(cmd),
        cwd=str(cwd) if cwd is not None else None,
        env=dict(env) if env is not None else None,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
        **_win32_subprocess_kwargs(),
    )


def _atomic_write_json(path: Path, data: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, indent=2, sort_keys=False) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(payload)
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _remove_tree_readonly_safe(path: Path) -> None:
    def _on_error(func: Callable[..., Any], target: str, _exc: Any) -> None:
        try:
            os.chmod(target, stat.S_IWRITE | stat.S_IREAD)
            func(target)
        except OSError:
            pass

    if path.exists():
        shutil.rmtree(path, onerror=_on_error)


def validate_ssh_host(host: str) -> str:
    """Strictly validate SSH host alias to block option and shell injection."""
    if not isinstance(host, str) or not host:
        raise ConfigError("SSH host must be a non-empty alias matching ^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
    if host.startswith("-") or not SSH_HOST_RE.fullmatch(host):
        raise ConfigError(
            "Invalid SSH host alias (must match ^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$ and cannot start with '-')"
        )
    return host


def validate_run_id(run_id: str) -> str:
    if not isinstance(run_id, str) or not RUN_ID_RE.fullmatch(run_id):
        raise ConfigError("Invalid run_id (must match ^[a-z0-9][a-z0-9-]{3,63}$)")
    return run_id


def validate_cpus(value: Any) -> int | float:
    if isinstance(value, bool):
        raise ConfigError("remote_docker_cpus must be a positive number")
    if isinstance(value, (int, float)):
        if value <= 0:
            raise ConfigError("remote_docker_cpus must be > 0")
        return value
    raise ConfigError("remote_docker_cpus must be a positive number")


def validate_memory(value: Any) -> str:
    if not isinstance(value, str) or not MEMORY_RE.fullmatch(value.strip()):
        raise ConfigError("remote_docker_memory must match ^[1-9][0-9]*[bkmgBKMG]?$ (e.g. '4g')")
    return value.strip()


def remote_shell_path(raw_path: str) -> str:
    """Quote a POSIX remote path safely while preserving leading ``~`` expansion."""
    if not isinstance(raw_path, str) or not raw_path:
        raise ConfigError("remote_cache_dir must be a non-empty POSIX path")
    if any(ch in raw_path for ch in ("\x00", "\n", "\r")) or raw_path.startswith("-"):
        raise ConfigError("remote_cache_dir contains forbidden control characters or leading '-'")
    normalized = raw_path.rstrip("/") if raw_path not in ("/", "~/") else raw_path
    if normalized == "~":
        return '"$HOME"'
    if normalized.startswith("~/"):
        rest = normalized[2:].lstrip("/")
        if not rest:
            return '"$HOME"'
        parts = [p for p in rest.split("/") if p]
        if any(p == ".." for p in parts):
            raise ConfigError("remote_cache_dir must not contain '..' traversal segments")
        return '"$HOME"/' + shlex.quote("/".join(parts))
    if normalized.startswith("/"):
        parts = [p for p in normalized.split("/") if p]
        if any(p == ".." for p in parts):
            raise ConfigError("remote_cache_dir must not contain '..' traversal segments")
        return shlex.quote("/" + "/".join(parts))
    raise ConfigError("remote_cache_dir must start with '~/' or '/'")


def _load_config(config_path: Path | None) -> dict[str, Any]:
    path = config_path if config_path is not None else DEFAULT_CONFIG_PATH
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(f"Failed to read local-ci config at $HOME/.config/local-ci/config.json: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError("local-ci config must be a JSON object")
    return data


def resolve_docker_backend(
    *,
    cli_ssh_host: str | None,
    docker_local: bool,
    force_local_docker: bool,
    no_docker: bool,
    env: Mapping[str, str] | None = None,
    config_path: Path | None = None,
) -> DockerBackend:
    """Resolve Docker backend following the pinned precedence contract.

    Order:
        1. ``--no-docker`` -> ``none``
        2. ``--ssh-host <alias>``
        3. ``--docker-local`` (refused if ``forbid_local_docker: true`` unless ``--force-local-docker``)
        4. env ``HERMES_CI_SSH_HOST``
        5. config ``ssh_host`` (``$HOME/.config/local-ci/config.json``)
        6. local Docker only if ``forbid_local_docker`` is not ``true`` (or ``--force-local-docker``),
           else fail-closed ``ConfigError`` (exit 2).
    """
    environ = os.environ if env is None else env
    cfg = _load_config(config_path)

    forbid_local = bool(cfg.get("forbid_local_docker", False))
    remote_cache_dir = str(cfg.get("remote_cache_dir") or DEFAULT_REMOTE_CACHE_DIR)
    # Validate remote_cache_dir early so misconfigured paths always fail closed.
    remote_shell_path(remote_cache_dir)
    cpus = validate_cpus(cfg.get("remote_docker_cpus", DEFAULT_REMOTE_DOCKER_CPUS))
    memory = validate_memory(cfg.get("remote_docker_memory", DEFAULT_REMOTE_DOCKER_MEMORY))

    if no_docker:
        return DockerBackend(
            backend="none",
            ssh_host=None,
            remote_cache_dir=remote_cache_dir,
            cpus=cpus,
            memory=memory,
        )

    if cli_ssh_host is not None:
        return DockerBackend(
            backend="ssh",
            ssh_host=validate_ssh_host(cli_ssh_host),
            remote_cache_dir=remote_cache_dir,
            cpus=cpus,
            memory=memory,
        )

    if docker_local:
        if forbid_local and not force_local_docker:
            raise ConfigError(
                "Local Docker is disabled by forbid_local_docker in $HOME/.config/local-ci/config.json. "
                "Configure HERMES_CI_SSH_HOST / ssh_host for remote Docker, or pass --force-local-docker."
            )
        return DockerBackend(
            backend="local",
            ssh_host=None,
            remote_cache_dir=remote_cache_dir,
            cpus=cpus,
            memory=memory,
        )

    env_host = environ.get("HERMES_CI_SSH_HOST", "").strip()
    if env_host:
        return DockerBackend(
            backend="ssh",
            ssh_host=validate_ssh_host(env_host),
            remote_cache_dir=remote_cache_dir,
            cpus=cpus,
            memory=memory,
        )

    cfg_host_raw = cfg.get("ssh_host")
    if isinstance(cfg_host_raw, str) and cfg_host_raw.strip():
        return DockerBackend(
            backend="ssh",
            ssh_host=validate_ssh_host(cfg_host_raw.strip()),
            remote_cache_dir=remote_cache_dir,
            cpus=cpus,
            memory=memory,
        )

    if forbid_local and not force_local_docker:
        raise ConfigError(
            "No remote Docker host configured (HERMES_CI_SSH_HOST or ssh_host in "
            "$HOME/.config/local-ci/config.json) and forbid_local_docker is true. "
            "Set HERMES_CI_SSH_HOST=<ssh-host>, configure ssh_host, or pass --docker-local --force-local-docker."
        )

    return DockerBackend(
        backend="local",
        ssh_host=None,
        remote_cache_dir=remote_cache_dir,
        cpus=cpus,
        memory=memory,
    )


def _git_clean_env() -> dict[str, str]:
    strip = {
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_INDEX_FILE",
        "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_COMMON_DIR",
        "GIT_PREFIX",
        "GIT_SUPER_PREFIX",
    }
    env = {str(k): str(v) for k, v in os.environ.items() if k not in strip}
    env.setdefault("GIT_TERMINAL_PROMPT", "0")
    return env


def _git_stdout(repo: Path, *args: str) -> str:
    res = _run_cmd(["git", "-C", str(repo), *args], env=_git_clean_env(), timeout=60)
    if res.returncode != 0:
        raise ConfigError(f"git {' '.join(args)} failed: {res.stderr.strip() or res.stdout.strip()}")
    return res.stdout.strip()


def resolve_git_common_dir(repo: Path) -> Path:
    raw = _git_stdout(repo, "rev-parse", "--git-common-dir")
    p = Path(raw)
    return p if p.is_absolute() else (repo / p).resolve()


def resolve_refs(repo: Path, ref: str) -> tuple[str, str, bool]:
    """Return ``(head_sha, tree_sha, tree_clean)`` for ``ref`` in ``repo``."""
    head_sha = _git_stdout(repo, "rev-parse", "--verify", f"{ref}^{{commit}}")
    tree_sha = _git_stdout(repo, "rev-parse", "--verify", f"{ref}^{{tree}}")
    status = _git_stdout(repo, "status", "--porcelain", "--untracked-files=normal")
    tree_clean = status == ""
    return head_sha, tree_sha, tree_clean


def build_receipt(
    *,
    head_sha: str,
    tree_sha: str,
    tree_clean: bool,
    allow_dirty: bool,
    no_docker: bool,
    linux_only: bool,
    windows_only: bool,
    matrix_mode: str,
    docker_backend: str,
    windows_passed: bool,
    docker_linux_passed: bool,
    linux_python_versions: Sequence[str],
    gates: Mapping[str, str],
) -> dict[str, Any]:
    """Construct the SHA-bound receipt dict with zero private host metadata."""
    if matrix_mode not in ALLOWED_MATRIX_MODES:
        raise ConfigError(f"Invalid matrix_mode: {matrix_mode!r}")
    if docker_backend not in ALLOWED_BACKENDS:
        raise ConfigError(f"Invalid docker_backend: {docker_backend!r}")

    sanitized_gates: dict[str, str] = {}
    for key, val in gates.items():
        if val not in ALLOWED_GATE_STATUSES:
            raise ConfigError(f"Invalid gate status {val!r} for {key!r}")
        sanitized_gates[str(key)] = str(val)

    push_eligible = bool(
        tree_clean
        and not allow_dirty
        and not no_docker
        and not linux_only
        and not windows_only
        and windows_passed
        and docker_linux_passed
    )

    return {
        "version": 1,
        "head_sha": head_sha,
        "tree_sha": tree_sha,
        "tree_clean": bool(tree_clean),
        "push_eligible": push_eligible,
        "created_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "matrix_mode": matrix_mode,
        "docker_backend": docker_backend,
        "windows_passed": bool(windows_passed),
        "docker_linux_passed": bool(docker_linux_passed),
        "linux_python_versions": [str(v) for v in linux_python_versions],
        "gates": sanitized_gates,
        "unemulated_ci_targets": list(UNEMULATED_CI_TARGETS),
    }


def write_receipt(repo: Path, receipt: Mapping[str, Any]) -> Path:
    """Atomically write receipt to ``<git-common-dir>/local-ci-receipts/<head_sha>.json``."""
    head_sha = str(receipt.get("head_sha", ""))
    if not re.fullmatch(r"[0-9a-f]{40}", head_sha):
        raise ConfigError(f"Receipt head_sha must be 40-char lowercase hex, got {head_sha!r}")
    common_dir = resolve_git_common_dir(repo)
    out = common_dir / "local-ci-receipts" / f"{head_sha}.json"
    _atomic_write_json(out, receipt)
    return out


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def check_desktop_bundle_parity(
    root: Path,
    node_exe: str,
    runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> tuple[bool, str]:
    """Verify ``desktop/plugin.js`` SHA-256 bytes match before and after ``build.mjs``."""
    bundle = root / "desktop" / "plugin.js"
    build_script = root / "desktop-src" / "build.mjs"
    if not bundle.is_file():
        return False, "missing desktop/plugin.js before build"
    if not build_script.is_file():
        return False, "missing desktop-src/build.mjs"

    before = _sha256_file(bundle)
    run_fn = runner or _run_cmd
    res = run_fn([node_exe, str(build_script)], cwd=root)
    if res.returncode != 0:
        detail = (res.stderr or res.stdout or "").strip()
        return False, f"desktop-src/build.mjs exited {res.returncode}: {detail[:300]}"
    if not bundle.is_file():
        return False, "missing desktop/plugin.js after build"
    after = _sha256_file(bundle)
    if before != after:
        return (
            False,
            f"desktop/plugin.js SHA-256 mismatch: before={before[:12]} after={after[:12]}",
        )
    return True, f"SHA-256 match {after[:12]}"


def _check_py311_ast(root: Path) -> tuple[bool, str]:
    checked = 0
    for path in sorted(root.rglob("*.py")):
        rel_parts = path.relative_to(root).parts
        if rel_parts and (rel_parts[0] in _AST_SKIP_DIRS or rel_parts[0].startswith(".venv")):
            continue
        try:
            source = path.read_text(encoding="utf-8")
            ast.parse(source, filename=str(path), feature_version=(3, 11))
        except (OSError, UnicodeDecodeError, SyntaxError) as exc:
            return False, f"{path.relative_to(root).as_posix()}: {exc}"
        checked += 1
    return True, f"ast syntax check (3.11): OK ({checked} files)"


def _safe_extract_tar(tf: tarfile.TarFile, dest: Path) -> None:
    dest_resolved = dest.resolve()
    members = tf.getmembers()
    for member in members:
        name = member.name
        if name.startswith(("/", "\\")) or ".." in Path(name).parts:
            raise ConfigError(f"Unsafe archive member path: {name!r}")
        target = (dest / name).resolve()
        if target != dest_resolved and not target.is_relative_to(dest_resolved):
            raise ConfigError(f"Archive member escapes sandbox: {name!r}")
    if hasattr(tarfile, "data_filter"):
        tf.extractall(dest, members=members, filter="data")
    else:
        tf.extractall(dest, members=members)


def export_git_archive(repo: Path, ref: str, dest: Path) -> None:
    """Export ``ref`` cleanly into ``dest`` via ``git archive`` (no ``.git`` inside)."""
    dest.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryFile() as tmp_tar:
        proc = subprocess.run(
            ["git", "-C", str(repo), "archive", "--format=tar", ref],
            stdout=tmp_tar,
            stderr=subprocess.PIPE,
            env=_git_clean_env(),
            timeout=120,
            check=False,
            **_win32_subprocess_kwargs(),
        )
        if proc.returncode != 0:
            err = (proc.stderr or b"").decode("utf-8", errors="replace").strip()
            raise ConfigError(f"git archive failed for ref {ref!r}: {err}")
        tmp_tar.seek(0)
        with tarfile.open(fileobj=tmp_tar, mode="r:") as tf:
            _safe_extract_tar(tf, dest)


def _detect_hermes_agent_dir(explicit: Path | None) -> Path | None:
    if explicit is not None:
        return explicit if explicit.is_dir() else None
    candidates: list[Path] = []
    hermes_home = os.environ.get("HERMES_HOME")
    if hermes_home:
        candidates.append(Path(hermes_home) / "hermes-agent")
    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        candidates.append(Path(local_app) / "hermes" / "hermes-agent")
    candidates.append(Path.home() / ".hermes" / "hermes-agent")
    for cand in candidates:
        if (cand / "hermes_sdk").is_dir():
            return cand
    return None


def _python_can_import(python_exe: str, module: str, env: Mapping[str, str]) -> bool:
    res = _run_cmd([python_exe, "-c", f"import {module}"], env=env, timeout=30)
    return res.returncode == 0


def _print_step(label: str, status: str, detail: str = "") -> None:
    suffix = f" ({detail})" if detail else ""
    print(f"[local-ci] {label}: {status.upper()}{suffix}", flush=True)


def run_native_lane(
    *,
    repo: Path,
    ref: str,
    python_exe: str | None = None,
    hermes_agent_dir: Path | None = None,
) -> tuple[bool, dict[str, str]]:
    """Run native host gates on a clean ``git archive`` export (+ live repo hygiene)."""
    gates: dict[str, str] = {}
    py = python_exe or sys.executable
    node = shutil.which("node")
    hermes = shutil.which("hermes")
    base_env = dict(os.environ)
    base_env.setdefault("PYTHONUTF8", "1")
    base_env.setdefault("PYTHONIOENCODING", "utf-8")
    base_env.setdefault("PYTHONDONTWRITEBYTECODE", "1")

    detected_agent = _detect_hermes_agent_dir(hermes_agent_dir)
    if detected_agent is not None and not _python_can_import(py, "hermes_sdk", base_env):
        existing_pp = base_env.get("PYTHONPATH", "")
        base_env["PYTHONPATH"] = (
            f"{detected_agent}{os.pathsep}{existing_pp}" if existing_pp else str(detected_agent)
        )

    if "HERMES_DESKTOP_NODE_MODULES" not in base_env and detected_agent is not None:
        nm = detected_agent / "apps" / "desktop" / "node_modules"
        if nm.is_dir():
            base_env["HERMES_DESKTOP_NODE_MODULES"] = str(nm)

    prefix = "windows" if os.name == "nt" else "native"
    summary_key = "windows_311" if os.name == "nt" else "native_host"
    all_ok = True

    def _record(name: str, ok: bool, detail: str = "") -> None:
        nonlocal all_ok
        status = "pass" if ok else "fail"
        gates[name] = status
        if not ok:
            all_ok = False
        _print_step(name, status, detail)

    # 1. Live repo-root tree hygiene (enables git-index checks: CRLF, exec bits, case collisions).
    repo_hygiene = repo / "scripts" / "check_tree_hygiene.py"
    if repo_hygiene.is_file():
        res = _run_cmd([py, str(repo_hygiene), "--root", str(repo)], cwd=repo, env=base_env)
        detail = "" if res.returncode == 0 else (res.stderr or res.stdout).strip()[:240]
        _record("repo_tree_hygiene", res.returncode == 0, detail)
    else:
        gates["repo_tree_hygiene"] = "skip"
        _print_step("repo_tree_hygiene", "skip", "script not present")

    sbx = Path(tempfile.mkdtemp(prefix="local-ci-sbx-"))
    try:
        export_git_archive(repo, ref, sbx)

        # 2. Version lockstep
        res = _run_cmd([py, str(sbx / "scripts" / "bump_version.py"), "--check"], cwd=sbx, env=base_env)
        _record(f"{prefix}_bump_version", res.returncode == 0, "" if res.returncode == 0 else (res.stderr or res.stdout).strip()[:240])

        # 3. Doc truth
        res = _run_cmd([py, str(sbx / "scripts" / "verify_doc_truth.py")], cwd=sbx, env=base_env)
        _record(f"{prefix}_verify_doc_truth", res.returncode == 0, "" if res.returncode == 0 else (res.stderr or res.stdout).strip()[:240])

        # 4. Clean-export tree hygiene (if present)
        sbx_hygiene = sbx / "scripts" / "check_tree_hygiene.py"
        if sbx_hygiene.is_file():
            res = _run_cmd([py, str(sbx_hygiene), "--root", str(sbx)], cwd=sbx, env=base_env)
            _record(f"{prefix}_tree_hygiene", res.returncode == 0, "" if res.returncode == 0 else (res.stderr or res.stdout).strip()[:240])
        else:
            gates[f"{prefix}_tree_hygiene"] = "skip"

        # 5. Clean-export workflow linter (if present)
        sbx_wf = sbx / "scripts" / "check_workflows.py"
        if sbx_wf.is_file():
            res = _run_cmd([py, str(sbx_wf), "--root", str(sbx)], cwd=sbx, env=base_env)
            _record(f"{prefix}_workflows", res.returncode == 0, "" if res.returncode == 0 else (res.stderr or res.stdout).strip()[:240])
        else:
            gates[f"{prefix}_workflows"] = "skip"

        # 6. Python 3.11 AST syntax check
        ast_ok, ast_detail = _check_py311_ast(sbx)
        _record(f"{prefix}_py311_ast", ast_ok, ast_detail)

        # 7. Desktop build + SHA-256 parity (no git diff inside clean export)
        if node is None:
            _record(f"{prefix}_desktop_build_parity", False, "node executable not found")
            _record(f"{prefix}_desktop_surface", False, "node executable not found")
        else:
            par_ok, par_detail = check_desktop_bundle_parity(
                sbx,
                node,
                runner=lambda cmd, cwd, env=None: _run_cmd(cmd, cwd=cwd, env=env or base_env),
            )
            _record(f"{prefix}_desktop_build_parity", par_ok, par_detail)

            res = _run_cmd([node, str(sbx / "desktop-src" / "surface.test.mjs")], cwd=sbx, env=base_env)
            _record(f"{prefix}_desktop_surface", res.returncode == 0, "" if res.returncode == 0 else (res.stderr or res.stdout).strip()[:240])

        # 8. pytest suite in isolated temp HERMES_HOME
        pytest_home = sbx.parent / f"{sbx.name}-hermes-home"
        pytest_home.mkdir(parents=True, exist_ok=True)
        try:
            pt_env = dict(base_env)
            pt_env["HERMES_HOME"] = str(pytest_home)
            res = _run_cmd([py, "-m", "pytest", "tests", "-q", "--tb=short"], cwd=sbx, env=pt_env)
            tail = (res.stdout.strip().splitlines() or [""])[-1]
            _record(f"{prefix}_pytest", res.returncode == 0, tail[:240] if res.returncode == 0 else (res.stderr or res.stdout).strip()[-240:])
        finally:
            _remove_tree_readonly_safe(pytest_home)

        # 9. hermes plugins validate + doctor
        if hermes is None:
            _record(f"{prefix}_hermes_validate", False, "hermes CLI not found")
            _record(f"{prefix}_hermes_doctor", False, "hermes CLI not found")
        else:
            res = _run_cmd([hermes, "plugins", "validate", ".", "--require-sdk", "--install-deps"], cwd=sbx, env=base_env)
            val_ok = res.returncode == 0 and "Validation passed" in (res.stdout + res.stderr)
            _record(f"{prefix}_hermes_validate", val_ok, "" if val_ok else (res.stderr or res.stdout).strip()[-240:])

            res = _run_cmd([hermes, "plugins", "doctor", ".", "--ci"], cwd=sbx, env=base_env)
            _record(f"{prefix}_hermes_doctor", res.returncode == 0, "" if res.returncode == 0 else (res.stderr or res.stdout).strip()[-240:])
    finally:
        _remove_tree_readonly_safe(sbx)

    gates[summary_key] = "pass" if all_ok else "fail"
    return all_ok, gates


def _dockerfile_for_python(ver: str) -> str:
    if not PY_VERSION_RE.fullmatch(ver):
        raise ConfigError(f"Invalid Python version: {ver!r}")
    return (
        f"FROM python:{ver}-slim\n"
        "RUN apt-get update && apt-get install -y --no-install-recommends "
        "git curl ca-certificates xz-utils && rm -rf /var/lib/apt/lists/*\n"
        "RUN arch=\"$(dpkg --print-architecture)\" "
        "&& case \"$arch\" in amd64) node_arch=x64;; arm64) node_arch=arm64;; *) exit 1;; esac "
        "&& node_ver=v22.24.0 "
        "&& pkg=\"node-${node_ver}-linux-${node_arch}.tar.xz\" "
        "&& curl -fsSLO \"https://nodejs.org/dist/${node_ver}/${pkg}\" "
        "&& curl -fsSLO \"https://nodejs.org/dist/${node_ver}/SHASUMS256.txt\" "
        "&& grep \" ${pkg}$\" SHASUMS256.txt | sha256sum -c - "
        "&& tar -xJf \"${pkg}\" -C /usr/local --strip-components=1 "
        "&& rm -f \"${pkg}\" SHASUMS256.txt\n"
        "RUN pip install --no-cache-dir pytest pyyaml fastapi httpx\n"
        "RUN git clone --depth 1 --branch v1.1.1 https://github.com/NousResearch/hermes-agent.git /opt/hermes-agent "
        "&& pip install --no-deps --no-cache-dir -e /opt/hermes-agent\n"
        "RUN mkdir -p /opt/desktop-deps && cd /opt/desktop-deps "
        "&& npm init -y >/dev/null 2>&1 "
        "&& npm install --no-audit --no-fund --no-package-lock react@^19.3.0 react-dom@^19.3.0\n"
    )


def _container_py311_ast_snippet() -> str:
    return (
        "import ast\n"
        "from pathlib import Path\n"
        "root = Path('/work')\n"
        "skip = {'.git', 'tests', 'docs', '__pycache__', '.pytest_cache', 'node_modules', '.venv'}\n"
        "checked = 0\n"
        "for p in sorted(root.rglob('*.py')):\n"
        "    parts = p.relative_to(root).parts\n"
        "    if parts and (parts[0] in skip or parts[0].startswith('.venv')):\n"
        "        continue\n"
        "    ast.parse(p.read_text(encoding='utf-8'), filename=str(p), feature_version=(3, 11))\n"
        "    checked += 1\n"
        "print(f'ast syntax check (3.11): OK ({checked} files)')\n"
    )


def _container_ci_script() -> str:
    """Return POSIX bash script executed inside Linux Docker CI containers."""
    ast_cmd = f"python3 -c {shlex.quote(_container_py311_ast_snippet())}"
    return "\n".join(
        [
            "set -euo pipefail",
            "python3 scripts/bump_version.py --check",
            "python3 scripts/verify_doc_truth.py",
            "if [ -f scripts/check_tree_hygiene.py ]; then python3 scripts/check_tree_hygiene.py --root /work; fi",
            "if [ -f scripts/check_workflows.py ]; then python3 scripts/check_workflows.py --root /work; fi",
            ast_cmd,
            'BEFORE="$(sha256sum desktop/plugin.js | awk \'{print $1}\')"',
            "node desktop-src/build.mjs",
            'AFTER="$(sha256sum desktop/plugin.js | awk \'{print $1}\')"',
            'if [ "$BEFORE" != "$AFTER" ]; then echo "desktop/plugin.js SHA-256 mismatch: $BEFORE != $AFTER" >&2; exit 1; fi',
            'echo "desktop/plugin.js SHA-256 match: ${AFTER:0:12}"',
            "node desktop-src/surface.test.mjs",
            "HERMES_HOME=/tmp/ci-hermes-home python3 -m pytest -o cache_dir=/tmp/pytest-cache tests -q --tb=short",
        ]
    )


def _docker_build_image_shell_cmd(ver: str, quoted_images_dir: str) -> str:
    dockerfile = _dockerfile_for_python(ver)
    tag = f"{IMAGE_REPO}:{ver}"
    img_dir_expr = f"{quoted_images_dir}/py-{shlex.quote(ver)}"
    return (
        f"mkdir -p {img_dir_expr} && "
        f"printf %s {shlex.quote(dockerfile)} > {img_dir_expr}/Dockerfile && "
        f"docker build -t {shlex.quote(tag)} {img_dir_expr}"
    )


def _default_archive_streamer(repo: Path, ref: str, ssh_cmd: Sequence[str]) -> int:
    """Stream ``git archive --format=tar <ref>`` directly into ``ssh`` stdin."""
    git_proc = subprocess.Popen(
        ["git", "-C", str(repo), "archive", "--format=tar", ref],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=_git_clean_env(),
        **_win32_subprocess_kwargs(),
    )
    assert git_proc.stdout is not None
    ssh_proc = subprocess.Popen(
        list(ssh_cmd),
        stdin=git_proc.stdout,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        **_win32_subprocess_kwargs(),
    )
    git_proc.stdout.close()
    git_proc.stdout = None
    _ssh_out, ssh_err = ssh_proc.communicate(timeout=300)
    _git_out, git_err = git_proc.communicate(timeout=60)
    if git_proc.returncode != 0:
        sys.stderr.write(f"[local-ci] git archive failed: {(git_err or b'').decode('utf-8', 'replace')}\n")
        return git_proc.returncode or 1
    if ssh_proc.returncode != 0:
        sys.stderr.write(f"[local-ci] remote extract failed: {(ssh_err or b'').decode('utf-8', 'replace')}\n")
        return ssh_proc.returncode or 1
    return 0


def _ssh_cmd(ssh_host: str, remote_cmd: str) -> list[str]:
    return ["ssh", "-o", "BatchMode=yes", ssh_host, remote_cmd]


def _container_run_args(
    *,
    image_tag: str,
    container_name: str,
    cpus: int | float,
    memory: str,
    mount_src: str,
    script: str,
) -> list[str]:
    return [
        "docker",
        "run",
        "--rm",
        "--cpus",
        str(cpus),
        "--memory",
        memory,
        "--name",
        container_name,
        "-e",
        "HERMES_DESKTOP_NODE_MODULES=/opt/desktop-deps/node_modules",
        "-e",
        "PYTHONUTF8=1",
        "-e",
        "PYTHONIOENCODING=utf-8",
        "-e",
        "PYTHONDONTWRITEBYTECODE=1",
        "-v",
        f"{mount_src}:/work",
        "-w",
        "/work",
        image_tag,
        "bash",
        "-lc",
        script,
    ]


def _docker_run_shell_cmd(
    *,
    image_tag: str,
    container_name: str,
    cpus: int | float,
    memory: str,
    quoted_remote_run_dir: str,
    script: str,
) -> str:
    parts = [
        "docker",
        "run",
        "--rm",
        "--cpus",
        str(cpus),
        "--memory",
        memory,
        "--name",
        container_name,
        "-e",
        "HERMES_DESKTOP_NODE_MODULES=/opt/desktop-deps/node_modules",
        "-e",
        "PYTHONUTF8=1",
        "-e",
        "PYTHONIOENCODING=utf-8",
        "-e",
        "PYTHONDONTWRITEBYTECODE=1",
        "-v",
        f"{quoted_remote_run_dir}:/work",
        "-w",
        "/work",
        image_tag,
        "bash",
        "-lc",
        script,
    ]
    # Preserve "$HOME" expansion in the -v mount source while quoting all other args strictly.
    rendered: list[str] = []
    for idx, tok in enumerate(parts):
        if idx > 0 and parts[idx - 1] == "-v":
            rendered.append(f"{quoted_remote_run_dir}:/work")
        else:
            rendered.append(shlex.quote(tok))
    return " ".join(rendered)


def run_remote_ssh_docker_lane(
    *,
    repo: Path,
    ref: str,
    backend: DockerBackend,
    python_versions: Sequence[str],
    build_images: bool = False,
    run_id: str | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
    archive_streamer: Callable[[Path, str, Sequence[str]], int] | None = None,
) -> tuple[bool, dict[str, str], list[str]]:
    """Stream clean archive over SSH and run Linux Docker gates; always clean up remote run dir."""
    if backend.backend != "ssh" or not backend.ssh_host:
        raise ConfigError("run_remote_ssh_docker_lane requires an SSH DockerBackend")
    ssh_host = validate_ssh_host(backend.ssh_host)
    rid = validate_run_id(run_id or f"{secrets.token_hex(6)}")
    cpus = validate_cpus(backend.cpus)
    memory = validate_memory(backend.memory)
    quoted_cache = remote_shell_path(backend.remote_cache_dir)
    quoted_run_dir = f"{quoted_cache}/runs/{shlex.quote(rid)}"
    quoted_images_dir = f"{quoted_cache}/images"

    run_fn = runner or _run_cmd
    stream_fn = archive_streamer or _default_archive_streamer

    gates: dict[str, str] = {}
    passed_versions: list[str] = []
    all_ok = True
    script = _container_ci_script()

    try:
        extract_cmd = _ssh_cmd(
            ssh_host,
            f"mkdir -p {quoted_run_dir} && tar -xf - -C {quoted_run_dir}",
        )
        rc = stream_fn(repo, ref, extract_cmd)
        if rc != 0:
            for ver in python_versions:
                gates[f"linux_{ver.replace('.', '')}"] = "fail"
            return False, gates, passed_versions

        for ver in python_versions:
            if not PY_VERSION_RE.fullmatch(ver):
                raise ConfigError(f"Invalid Python version: {ver!r}")
            gate_key = f"linux_{ver.replace('.', '')}"
            image_tag = f"{IMAGE_REPO}:{ver}"
            inspect_res = run_fn(_ssh_cmd(ssh_host, f"docker image inspect {shlex.quote(image_tag)}"))
            if inspect_res.returncode != 0:
                if build_images:
                    build_cmd = _docker_build_image_shell_cmd(ver, quoted_images_dir)
                    build_res = run_fn(_ssh_cmd(ssh_host, build_cmd))
                    if build_res.returncode != 0:
                        gates[gate_key] = "fail"
                        all_ok = False
                        _print_step(gate_key, "fail", f"failed to build {image_tag}")
                        continue
                else:
                    gates[gate_key] = "fail"
                    all_ok = False
                    _print_step(
                        gate_key,
                        "fail",
                        f"missing remote image {image_tag}; provision it or pass --build-images",
                    )
                    continue

            container_name = f"local-ci-run-{rid}-py{ver.replace('.', '')}"
            docker_cmd = _docker_run_shell_cmd(
                image_tag=image_tag,
                container_name=container_name,
                cpus=cpus,
                memory=memory,
                quoted_remote_run_dir=quoted_run_dir,
                script=script,
            )
            res = run_fn(_ssh_cmd(ssh_host, docker_cmd))
            if res.returncode == 0:
                gates[gate_key] = "pass"
                passed_versions.append(ver)
                _print_step(gate_key, "pass", image_tag)
            else:
                gates[gate_key] = "fail"
                all_ok = False
                detail = (res.stderr or res.stdout or "").strip()[-240:]
                _print_step(gate_key, "fail", detail)
    finally:
        # Always remove only this run's staging directory; never run global docker prune.
        try:
            cleanup_res = run_fn(_ssh_cmd(ssh_host, f"rm -rf {quoted_run_dir}"))
            if cleanup_res.returncode != 0:
                print(
                    f"[local-ci] WARN: remote staging cleanup exited {cleanup_res.returncode} for run {rid}",
                    file=sys.stderr,
                )
        except Exception as exc:
            print(f"[local-ci] WARN: remote staging cleanup error for run {rid}: {exc}", file=sys.stderr)

    return all_ok, gates, passed_versions


def run_local_docker_lane(
    *,
    repo: Path,
    ref: str,
    backend: DockerBackend,
    python_versions: Sequence[str],
    build_images: bool = False,
    run_id: str | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> tuple[bool, dict[str, str], list[str]]:
    """Run Linux Docker gates locally (only when permitted by policy)."""
    run_fn = runner or _run_cmd
    if shutil.which("docker") is None:
        raise ConfigError("docker CLI not found in PATH")
    info = run_fn(["docker", "info"])
    if info.returncode != 0:
        raise ConfigError("local Docker daemon is not reachable")

    rid = validate_run_id(run_id or f"{secrets.token_hex(6)}")
    cpus = validate_cpus(backend.cpus)
    memory = validate_memory(backend.memory)
    gates: dict[str, str] = {}
    passed_versions: list[str] = []
    all_ok = True
    script = _container_ci_script()

    sbx = Path(tempfile.mkdtemp(prefix=f"local-ci-docker-{rid}-"))
    try:
        export_git_archive(repo, ref, sbx)
        for ver in python_versions:
            if not PY_VERSION_RE.fullmatch(ver):
                raise ConfigError(f"Invalid Python version: {ver!r}")
            gate_key = f"linux_{ver.replace('.', '')}"
            image_tag = f"{IMAGE_REPO}:{ver}"
            inspect_res = run_fn(["docker", "image", "inspect", image_tag])
            if inspect_res.returncode != 0:
                if build_images:
                    img_dir = sbx.parent / f"local-ci-img-{rid}-{ver}"
                    img_dir.mkdir(parents=True, exist_ok=True)
                    try:
                        (img_dir / "Dockerfile").write_text(_dockerfile_for_python(ver), encoding="utf-8")
                        build_res = run_fn(["docker", "build", "-t", image_tag, str(img_dir)])
                    finally:
                        _remove_tree_readonly_safe(img_dir)
                    if build_res.returncode != 0:
                        gates[gate_key] = "fail"
                        all_ok = False
                        _print_step(gate_key, "fail", f"failed to build {image_tag}")
                        continue
                else:
                    gates[gate_key] = "fail"
                    all_ok = False
                    _print_step(gate_key, "fail", f"missing image {image_tag}; pass --build-images")
                    continue

            container_name = f"local-ci-run-{rid}-py{ver.replace('.', '')}"
            cmd = _container_run_args(
                image_tag=image_tag,
                container_name=container_name,
                cpus=cpus,
                memory=memory,
                mount_src=str(sbx),
                script=script,
            )
            res = run_fn(cmd)
            if res.returncode == 0:
                gates[gate_key] = "pass"
                passed_versions.append(ver)
                _print_step(gate_key, "pass", image_tag)
            else:
                gates[gate_key] = "fail"
                all_ok = False
                detail = (res.stderr or res.stdout or "").strip()[-240:]
                _print_step(gate_key, "fail", detail)
    finally:
        _remove_tree_readonly_safe(sbx)

    return all_ok, gates, passed_versions


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--repo", type=Path, default=REPO_ROOT, help="Repository root path")
    parser.add_argument("--ref", default="HEAD", help="Git ref to export via git archive (default: HEAD)")
    parser.add_argument(
        "--matrix",
        choices=("fast", "full"),
        default="fast",
        help="Linux Python matrix: fast (3.11) or full (3.11, 3.12, 3.13)",
    )
    lane_group = parser.add_mutually_exclusive_group()
    lane_group.add_argument("--linux-only", action="store_true", help="Run only Docker Linux lane (push_eligible: false)")
    lane_group.add_argument("--windows-only", action="store_true", help="Run only native host lane (push_eligible: false)")
    parser.add_argument("--no-docker", action="store_true", help="Skip Docker Linux lane (ALWAYS push_eligible: false)")
    parser.add_argument("--allow-dirty", action="store_true", help="Allow dirty worktree (ALWAYS push_eligible: false)")
    parser.add_argument("--ssh-host", dest="ssh_host", default=None, help="Explicit remote SSH host alias")
    parser.add_argument("--docker-local", action="store_true", help="Use local Docker daemon (if permitted)")
    parser.add_argument("--force-local-docker", action="store_true", help="Override forbid_local_docker policy")
    parser.add_argument("--build-images", action="store_true", help="Build missing local-ci-hermes-py:<ver> images")
    parser.add_argument("--python", dest="python_exe", default=None, help="Explicit Python executable for native lane")
    parser.add_argument("--hermes-agent", type=Path, default=None, help="Explicit hermes-agent source root")
    parser.add_argument("--json-out", type=Path, default=None, help="Also write receipt JSON to this path")
    parser.add_argument("--dry-run", action="store_true", help="Validate config and print plan without executing")
    return parser


def preflight_docker_backend(backend: DockerBackend) -> None:
    """Fail fast (ConfigError -> exit 2) if required CLI/daemon is missing before running native gates."""
    if backend.backend == "ssh":
        if shutil.which("ssh") is None:
            raise ConfigError("ssh CLI not found in PATH (required for remote Docker backend)")
    elif backend.backend == "local":
        if shutil.which("docker") is None:
            raise ConfigError(
                "docker CLI not found in PATH. Configure HERMES_CI_SSH_HOST for remote Docker "
                "or install/start local Docker."
            )
        info = _run_cmd(["docker", "info"], timeout=30)
        if info.returncode != 0:
            raise ConfigError("local Docker daemon is not reachable")


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        rec = getattr(stream, "reconfigure", None)
        if callable(rec):
            try:
                rec(encoding="utf-8", errors="replace")
            except Exception:
                pass

    parser = _build_parser()
    args = parser.parse_args(argv)
    repo = args.repo.resolve()

    try:
        skip_docker = bool(args.no_docker or args.windows_only)
        backend = resolve_docker_backend(
            cli_ssh_host=args.ssh_host,
            docker_local=bool(args.docker_local),
            force_local_docker=bool(args.force_local_docker),
            no_docker=skip_docker,
        )
        head_sha, tree_sha, tree_clean = resolve_refs(repo, args.ref)
        if not tree_clean and not args.allow_dirty:
            raise ConfigError(
                "Working tree is dirty. Commit/stash changes before running local_ci.py, "
                "or pass --allow-dirty for diagnostic runs (push_eligible will be false)."
            )
    except ConfigError as exc:
        print(f"[local-ci] ERROR: {exc}", file=sys.stderr)
        return 2

    py_versions = list(MATRIX_PYTHON_VERSIONS[args.matrix])
    run_native = not args.linux_only
    run_docker = not skip_docker

    if run_docker and not args.dry_run:
        try:
            preflight_docker_backend(backend)
        except ConfigError as exc:
            print(f"[local-ci] ERROR: {exc}", file=sys.stderr)
            return 2

    if args.dry_run:
        plan = {
            "head_sha": head_sha,
            "tree_sha": tree_sha,
            "tree_clean": tree_clean,
            "matrix_mode": args.matrix,
            "docker_backend": backend.backend,
            "run_native": run_native,
            "run_docker": run_docker,
            "linux_python_versions": py_versions if run_docker else [],
            "images": [f"{IMAGE_REPO}:{v}" for v in py_versions] if run_docker else [],
            "cpus": backend.cpus,
            "memory": backend.memory,
            "push_eligible_if_all_pass": bool(
                tree_clean
                and not args.allow_dirty
                and not args.no_docker
                and not args.linux_only
                and not args.windows_only
            ),
            "unemulated_ci_targets": list(UNEMULATED_CI_TARGETS),
        }
        print(json.dumps(plan, indent=2))
        return 0

    all_gates: dict[str, str] = {}
    windows_passed = False
    docker_linux_passed = False
    passed_linux_versions: list[str] = []

    if run_native:
        native_ok, native_gates = run_native_lane(
            repo=repo,
            ref=args.ref,
            python_exe=args.python_exe,
            hermes_agent_dir=args.hermes_agent,
        )
        all_gates.update(native_gates)
        windows_passed = bool(os.name == "nt" and native_ok)
    else:
        native_ok = True
        all_gates["windows_311"] = "skip"

    if run_docker:
        try:
            if backend.backend == "ssh":
                docker_ok, docker_gates, passed_linux_versions = run_remote_ssh_docker_lane(
                    repo=repo,
                    ref=args.ref,
                    backend=backend,
                    python_versions=py_versions,
                    build_images=bool(args.build_images),
                )
            elif backend.backend == "local":
                docker_ok, docker_gates, passed_linux_versions = run_local_docker_lane(
                    repo=repo,
                    ref=args.ref,
                    backend=backend,
                    python_versions=py_versions,
                    build_images=bool(args.build_images),
                )
            else:
                raise ConfigError(f"Unexpected docker backend: {backend.backend!r}")
        except ConfigError as exc:
            print(f"[local-ci] ERROR: {exc}", file=sys.stderr)
            return 2
        all_gates.update(docker_gates)
        docker_linux_passed = bool(docker_ok)
    else:
        docker_ok = True
        for ver in py_versions:
            all_gates[f"linux_{ver.replace('.', '')}"] = "skip"

    receipt = build_receipt(
        head_sha=head_sha,
        tree_sha=tree_sha,
        tree_clean=tree_clean,
        allow_dirty=bool(args.allow_dirty),
        no_docker=bool(args.no_docker),
        linux_only=bool(args.linux_only),
        windows_only=bool(args.windows_only),
        matrix_mode=args.matrix,
        docker_backend=backend.backend,
        windows_passed=windows_passed,
        docker_linux_passed=docker_linux_passed,
        linux_python_versions=passed_linux_versions,
        gates=all_gates,
    )
    receipt_path = write_receipt(repo, receipt)
    if args.json_out is not None:
        _atomic_write_json(args.json_out, receipt)

    overall_ok = bool(native_ok and docker_ok)
    print(
        f"[local-ci] receipt={receipt_path} "
        f"push_eligible={receipt['push_eligible']} "
        f"overall={'PASS' if overall_ok else 'FAIL'}",
        flush=True,
    )
    return 0 if overall_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
