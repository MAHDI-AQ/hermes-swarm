"""Bounded shell execution for an in-submit ``evidence_cmd``.

Evidence is a trust boundary: ``_bus.verification`` refuses a command like
``pytest -q | tail`` as proof because the pipe reports ``tail``'s exit status, not
the test runner's. Auto-running keeps that rule instead of working around it:

- when a POSIX shell (or the Windows MSYS bash the host already uses) is
  available, the command runs as ``set -o pipefail; <cmd>`` and *that* prefixed
  string is what gets recorded, so the evidence row passes the existing
  ``_has_unguarded_pipe`` / ``_cmd_satisfies`` checks;
- with no pipefail-capable shell, a trailing ``| tail``/``| head`` sink is
  stripped before execution (output is captured anyway, so nothing is lost) and
  the stripped command is recorded;
- every run is bounded by a timeout and returns the stderr tail, never an
  exception.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from typing import Any

DEFAULT_TIMEOUT_S = 600.0
MIN_TIMEOUT_S = 5.0
MAX_TIMEOUT_S = 1800.0

#: A sink that masks its producer's exit status.
_MASKING_SINK_RE = re.compile(r"\s*\|\s*(?:tail|head|more)\b[^|;&]*$", re.IGNORECASE)


def timeout_from_env(default: float = DEFAULT_TIMEOUT_S) -> float:
    raw = os.environ.get("HERMES_SWARM_ORACLE_TIMEOUT_S", "")
    try:
        value = float(raw) if str(raw).strip() else float(default)
    except Exception:
        value = float(default)
    return max(MIN_TIMEOUT_S, min(MAX_TIMEOUT_S, value))


def clip_tail(text: Any, *, lines: int = 40, chars: int = 4000) -> str:
    """Last ``lines``/``chars`` of a stream, for a typed error payload."""
    body = str(text or "")
    if not body:
        return ""
    parts = body.replace("\r\n", "\n").replace("\r", "\n").splitlines()
    tail = "\n".join(parts[-max(1, int(lines)):])
    if len(tail) > chars:
        tail = tail[-chars:]
    return tail.strip()


def _strip_masking_sink(command: str) -> str:
    stripped = _MASKING_SINK_RE.sub("", str(command or "")).strip()
    return stripped or str(command or "").strip()


def _is_wsl_bash(path: str) -> bool:
    norm = str(path or "").replace("/", "\\").lower()
    return norm.endswith("\\system32\\bash.exe") or norm.endswith("\\sysnative\\bash.exe") or norm.endswith("\\syswow64\\bash.exe")


def _find_bash() -> str:
    """Resolve a usable POSIX bash on host; on Windows explicitly skip WSL ``System32\\bash.exe``."""
    if os.name != "nt":
        return str(shutil.which("bash") or "")
    candidates: list[str] = []
    for base in (
        os.environ.get("ProgramFiles"),
        os.environ.get("ProgramFiles(x86)"),
        os.path.join(os.environ.get("LOCALAPPDATA") or "", "Programs"),
    ):
        if base:
            candidates.append(os.path.join(base, "Git", "bin", "bash.exe"))
            candidates.append(os.path.join(base, "Git", "usr", "bin", "bash.exe"))
    for cand in candidates:
        if cand and os.path.isfile(cand):
            return cand
    found = str(shutil.which("bash") or "")
    if found and not _is_wsl_bash(found):
        return found
    return ""


def _resolve_python_cmd(command: str, *, for_cmd: bool = False) -> str:
    """Rewrite a bare leading ``python`` token when only ``python3``/``sys.executable`` exists."""
    cmd = str(command or "")
    if not cmd or shutil.which("python") is not None:
        return cmd
    if for_cmd:
        repl = subprocess.list2cmdline([sys.executable]) if sys.executable else "python3"
    else:
        repl = shlex.quote(sys.executable) if sys.executable else "python3"
    return re.sub(r"(^|[;&|]\s*)python(?=\s|$)", lambda m: f"{m.group(1)}{repl}", cmd)


def _has_pipefail_set(cmd: str) -> bool:
    return bool(re.search(r"\bset\s+(?:-[A-Za-z]*o\s+pipefail|-[A-Za-z]*pipefail)\b", str(cmd or ""), re.IGNORECASE))


def shell_plan(command: str) -> dict[str, Any]:
    """Decide the argv (and the recorded command string) for ``command``."""
    cmd = str(command or "").strip()
    if not cmd:
        return {"argv": [], "recorded": "", "shell": "", "pipefail": False, "stripped_sink": False}
    bash = _find_bash()
    if bash:
        exec_cmd = _resolve_python_cmd(cmd, for_cmd=False)
        prefix = "" if _has_pipefail_set(cmd) else "set -o pipefail; "
        recorded = prefix + cmd
        exec_recorded = prefix + exec_cmd
        return {"argv": [bash, "-c", exec_recorded], "recorded": recorded, "shell": "bash",
                "pipefail": True, "stripped_sink": False}
    stripped = _strip_masking_sink(cmd)
    if os.name == "nt":
        exec_cmd = _resolve_python_cmd(cmd, for_cmd=True)
        exec_stripped = _strip_masking_sink(exec_cmd)
        comspec = os.environ.get("COMSPEC") or "cmd.exe"
        # Always wrap exec_stripped in outer quotes: cmd.exe /d /s /c strips the
        # first and last quote pair unconditionally, even when the command itself
        # starts with a quoted exe path and ends with a quoted argument (OS-07).
        cmd_line = f'{subprocess.list2cmdline([comspec])} /d /s /c "{exec_stripped}"'
        return {"argv": cmd_line, "recorded": stripped, "shell": "cmd",
                "pipefail": False, "stripped_sink": stripped != cmd}
    exec_cmd = _resolve_python_cmd(cmd, for_cmd=False)
    exec_stripped = _strip_masking_sink(exec_cmd)
    return {"argv": ["/bin/sh", "-c", exec_stripped], "recorded": stripped, "shell": "sh",
            "pipefail": False, "stripped_sink": stripped != cmd}


def _as_text(raw: Any) -> str:
    if raw is None:
        return ""
    if isinstance(raw, bytes):
        return raw.decode("utf-8", errors="replace")
    return str(raw)


def run_command(
    command: str,
    *,
    cwd: str = "",
    timeout_s: float | None = None,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Run ``command`` once and return a bounded, JSON-serialisable result."""
    plan = shell_plan(command)
    if not plan["argv"]:
        return {"ok": False, "returncode": 127, "command": "", "requested": str(command or ""),
                "stdout_tail": "", "stderr_tail": "empty command", "elapsed_ms": 0.0,
                "timed_out": False, "shell": "", "pipefail": False, "stripped_sink": False}
    timeout = max(MIN_TIMEOUT_S, min(MAX_TIMEOUT_S, float(timeout_s or timeout_from_env())))
    work = cwd if (cwd and os.path.isdir(cwd)) else None
    kwargs: dict[str, Any] = {
        "cwd": work,
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": timeout,
        "env": env,
    }
    if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    started = time.monotonic()
    timed_out = False
    try:
        proc = subprocess.Popen(
            plan["argv"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            **{k: v for k, v in kwargs.items() if k not in ("capture_output", "timeout")},
        )
        try:
            out_raw, err_raw = proc.communicate(timeout=timeout)
            rc, out, err = int(proc.returncode or 0), _as_text(out_raw), _as_text(err_raw)
        except subprocess.TimeoutExpired as exc:
            timed_out = True
            rc = 124
            try:
                if os.name == "nt":
                    tk_kw: dict[str, Any] = {"capture_output": True, "timeout": 5}
                    if hasattr(subprocess, "CREATE_NO_WINDOW"):
                        tk_kw["creationflags"] = subprocess.CREATE_NO_WINDOW
                    subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], **tk_kw)
                else:
                    proc.kill()
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            try:
                out_tail, err_tail = proc.communicate(timeout=3)
            except Exception:
                out_tail, err_tail = exc.stdout, exc.stderr
            out = _as_text(out_tail or exc.stdout)
            err = _as_text(err_tail or exc.stderr) + f"\n[oracle] timed out after {timeout:g}s"
    except Exception as exc:
        rc, out, err = 126, "", f"[oracle] could not execute: {exc}"
    elapsed_ms = round((time.monotonic() - started) * 1000.0, 1)
    return {
        "ok": rc == 0,
        "returncode": rc,
        "command": plan["recorded"],
        "requested": str(command or ""),
        "stdout_tail": clip_tail(out),
        "stderr_tail": clip_tail(err),
        "elapsed_ms": elapsed_ms,
        "timed_out": timed_out,
        "shell": plan["shell"],
        "pipefail": plan["pipefail"],
        "stripped_sink": plan["stripped_sink"],
    }
