"""Canonical dependency-free git subprocess executor and environment scrubber."""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Mapping, Sequence
from typing import Any

#: Environment variables that redirect git away from explicit ``-C <cwd>``.
_GIT_REDIRECT_ENV_RE = re.compile(
    r"^GIT_(?:DIR|WORK_TREE|INDEX_FILE|OBJECT_DIRECTORY|COMMON_DIR|CEILING_DIRECTORIES"
    r"|ALTERNATE_OBJECT_DIRECTORIES|NAMESPACE|PREFIX|SUPER_PREFIX|CONFIG|EXEC_PATH)$",
    re.IGNORECASE,
)

DEFAULT_GIT_TIMEOUT_S = 30.0


def scrubbed_git_env(extra: Mapping[str, Any] | None = None) -> dict[str, str]:
    """Return a clean environment dict with repo-redirecting ``GIT_*`` vars removed."""
    env = {
        str(k): str(v)
        for k, v in os.environ.items()
        if not _GIT_REDIRECT_ENV_RE.match(str(k))
    }
    env.setdefault("GIT_TERMINAL_PROMPT", "0")
    if extra:
        for k, v in extra.items():
            if v is None:
                env.pop(str(k), None)
            else:
                env[str(k)] = str(v)
    return env


def git_creationflags() -> int:
    """Return ``CREATE_NO_WINDOW`` on Windows to prevent console flashing."""
    return int(getattr(subprocess, "CREATE_NO_WINDOW", 0) or 0) if os.name == "nt" else 0


def build_git_cmd(
    args: Sequence[str],
    *,
    cwd: str | os.PathLike[str] | None = None,
    readonly: bool = False,
) -> list[str]:
    """Build canonical git argv with quotepath/longpaths/optional-locks hygiene."""
    cmd: list[str] = ["git"]
    if readonly:
        cmd.append("--no-optional-locks")
    cmd.extend(["-c", "core.quotepath=false"])
    if os.name == "nt":
        cmd.extend(["-c", "core.longpaths=true"])
    if cwd is not None and str(cwd):
        cmd.extend(["-C", str(cwd)])
    cmd.extend(str(a) for a in args)
    return cmd


def run_git(
    args: Sequence[str],
    *,
    cwd: str | os.PathLike[str] | None = None,
    timeout: float = DEFAULT_GIT_TIMEOUT_S,
    text: bool = True,
    check: bool = False,
    env: Mapping[str, Any] | None = None,
    input_data: str | bytes | None = None,
    readonly: bool = False,
) -> subprocess.CompletedProcess[Any]:
    """Run git safely with scrubbed env, UTF-8 decoding, longpaths, and no console window."""
    cmd = build_git_cmd(args, cwd=cwd, readonly=readonly)
    run_env = scrubbed_git_env(env) if env is not None else scrubbed_git_env()
    kw: dict[str, Any] = {
        "input": input_data,
        "capture_output": True,
        "text": text,
        "timeout": timeout,
        "check": check,
        "env": run_env,
    }
    if text:
        kw["encoding"] = "utf-8"
        kw["errors"] = "replace"
    cflags = git_creationflags()
    if cflags:
        kw["creationflags"] = cflags
    return subprocess.run(cmd, **kw)


def identity_fallback_args(
    cwd: str | os.PathLike[str],
    *,
    fallback_name: str = "Hermes Swarm",
    fallback_email: str = "swarm@local",
) -> list[str]:
    """Return ``-c user.name/user.email`` args ONLY when unset in git config."""
    extra: list[str] = []
    try:
        un = run_git(["config", "--get", "user.name"], cwd=cwd, timeout=10.0, readonly=True)
        if un.returncode != 0 or not str(un.stdout or "").strip():
            extra.extend(["-c", f"user.name={fallback_name}"])
    except Exception:
        extra.extend(["-c", f"user.name={fallback_name}"])
    try:
        ue = run_git(["config", "--get", "user.email"], cwd=cwd, timeout=10.0, readonly=True)
        if ue.returncode != 0 or not str(ue.stdout or "").strip():
            extra.extend(["-c", f"user.email={fallback_email}"])
    except Exception:
        extra.extend(["-c", f"user.email={fallback_email}"])
    return extra
