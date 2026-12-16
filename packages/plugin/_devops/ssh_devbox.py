"""Wave 28.12 — First-class Direct-SSH / remote devbox mode.

For engineers whose code, compilers, GPUs and services live on a remote SSH host with no
local git checkout, this module provides:

* ``remote_ssh`` config loading from ``.swarm/project.yaml`` (with env overrides and
  best-effort auto-detection from ``OPS_LOG.md``);
* canonical ``(ssh_host, remote_relpath)`` claim keys so parallel SSH teammates never
  clobber the same remote file (claims are booked through the existing SQLite bus);
* SSH ``ControlMaster`` connection-multiplexing options exported as ``SWARM_SSH_OPTS``
  (registered with the host through ``ctx.register_session_env``);
* remote ``evidence_cmd`` / benchmark / checksum / git-diff capture that runs entirely
  over SSH and never requires a local git repository.

Every external process call goes through an injectable ``runner`` so tests stay hermetic.
Nothing here raises into a caller for operational failures; validation helpers raise
``ValueError`` for malformed inputs.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import socket  # noqa: F401  (kept for parity with runner helpers)
import subprocess
import time
from pathlib import Path
from typing import Any, Callable

SSH_OPTS_ENV = "SWARM_SSH_OPTS"
REMOTE_CLAIM_SCHEME = "ssh"
DEFAULT_CONTROL_PERSIST = "10m"
DEFAULT_SSH_TIMEOUT = 300
SESSION_ENV_NAMES: tuple[str, ...] = ("SWARM_SSH_OPTS",)

_HOST_RE = re.compile(r"^[A-Za-z0-9._@:%\[\]-]+$")
_REMOTE_DIFF_MARKER = "__SWARM_REMOTE_DIFF__"
_SHA256_LINE_RE = re.compile(r"^([0-9a-fA-F]{64})\s+\*?(.+?)\s*$")
_NUM = r"[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?"


# --------------------------------------------------------------------------- #
# Remote config
# --------------------------------------------------------------------------- #
def _yaml_load(text: str) -> Any:
    try:
        import yaml  # type: ignore[import-not-found]

        return yaml.safe_load(text)
    except Exception:
        return None


def _fallback_remote_ssh_parse(text: str) -> dict[str, Any]:
    """Tiny indentation-aware fallback for the ``remote_ssh:`` block."""
    out: dict[str, Any] = {}
    in_block = False
    block_indent = 0
    for raw_line in text.splitlines():
        if not raw_line.strip() or raw_line.lstrip().startswith("#"):
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        line = raw_line.strip()
        if not in_block:
            if line.startswith("remote_ssh:"):
                rest = line.split(":", 1)[1].strip()
                if rest:
                    out["host"] = rest.strip("\"'")
                    return out
                in_block = True
                block_indent = indent
            continue
        if indent <= block_indent:
            break
        if ":" in line:
            key, val = line.split(":", 1)
            out[key.strip()] = val.strip().strip("\"'")
    return out


def load_remote_ssh_config(project_root: str | os.PathLike[str] = "", *, env: dict[str, str] | None = None) -> dict[str, Any]:
    """Resolve ``remote_ssh`` {host, workdir, control_persist, ...} for a project.

    Precedence: environment overrides > ``.swarm/project.yaml`` > ``OPS_LOG.md`` sniff.
    Returns ``{"configured": bool, "host": ..., "workdir": ..., ...}``.
    """
    env_map = os.environ if env is None else env
    cfg: dict[str, Any] = {
        "configured": False,
        "host": "",
        "workdir": "",
        "control_persist": DEFAULT_CONTROL_PERSIST,
        "user": "",
        "port": None,
        "identity_file": "",
        "source": "",
    }
    root = Path(project_root).expanduser() if str(project_root or "").strip() else None
    if root is not None:
        cfg_path = root / ".swarm" / "project.yaml"
        if cfg_path.is_file():
            try:
                text = cfg_path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                text = ""
            data = _yaml_load(text)
            block: Any = data.get("remote_ssh") if isinstance(data, dict) else None
            if block is None and text:
                parsed = _fallback_remote_ssh_parse(text)
                block = parsed or None
            if isinstance(block, str) and block.strip():
                block = {"host": block.strip()}
            if isinstance(block, dict):
                host = str(block.get("host") or "").strip()
                if host:
                    cfg.update(
                        configured=True,
                        host=host,
                        workdir=str(block.get("workdir") or "").strip(),
                        control_persist=str(block.get("control_persist") or DEFAULT_CONTROL_PERSIST).strip() or DEFAULT_CONTROL_PERSIST,
                        user=str(block.get("user") or "").strip(),
                        port=block.get("port"),
                        identity_file=str(block.get("identity_file") or "").strip(),
                        source="project.yaml",
                    )
    # Environment overrides / Hermes SSH terminal backend hints.
    for env_host_key in ("SWARM_REMOTE_SSH_HOST", "HERMES_SSH_HOST"):
        val = str(env_map.get(env_host_key) or "").strip()
        if val and (not cfg["host"] or env_host_key == "SWARM_REMOTE_SSH_HOST"):
            cfg["host"] = val
            cfg["configured"] = True
            cfg["source"] = "env"
    for key, field in (
        ("SWARM_REMOTE_SSH_WORKDIR", "workdir"),
        ("HERMES_SSH_WORKDIR", "workdir"),
        ("SWARM_REMOTE_SSH_CONTROL_PERSIST", "control_persist"),
        ("SWARM_REMOTE_SSH_USER", "user"),
        ("SWARM_REMOTE_SSH_IDENTITY_FILE", "identity_file"),
    ):
        val = str(env_map.get(key) or "").strip()
        if val:
            if field == "workdir" and cfg["workdir"] and key.startswith("HERMES_"):
                continue
            cfg[field] = val
            if field == "control_persist":
                cfg["configured"] = cfg["configured"] or bool(cfg["host"])
    port_env = str(env_map.get("SWARM_REMOTE_SSH_PORT") or "").strip()
    if port_env.isdigit():
        cfg["port"] = int(port_env)
    # Auto-detect from OPS_LOG.md when no explicit config exists.
    if not cfg["host"] and root is not None:
        for log_path in (root / "OPS_LOG.md", root / ".swarm" / "OPS_LOG.md"):
            if not log_path.is_file():
                continue
            try:
                text = log_path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            m = re.search(r"\bssh\b([^\n]*)", text)
            host_found = ""
            if m:
                hm = re.search(r"([A-Za-z0-9._-]+@[A-Za-z0-9._-]+)", m.group(1))
                if hm:
                    host_found = hm.group(1)
            if not host_found:
                hm2 = re.search(r"(?mi)^\s*(?:remote_)?host\s*[:=]\s*([A-Za-z0-9._@-]+)\s*$", text)
                if hm2:
                    host_found = hm2.group(1).strip()
            if host_found:
                cfg["host"] = host_found
                cfg["configured"] = True
                cfg["source"] = "OPS_LOG.md"
                wm = re.search(r"\bcd\s+([/~][^\s;&|'\"`]*)", text)
                if wm and not cfg["workdir"]:
                    cfg["workdir"] = wm.group(1).strip()
                break
    return cfg


# --------------------------------------------------------------------------- #
# Canonical remote claim keys — (ssh_host, remote_relpath)
# --------------------------------------------------------------------------- #
def clean_host(host: Any) -> str:
    h = str(host or "").strip()
    if not h or not _HOST_RE.match(h) or h.startswith("-"):
        raise ValueError(f"invalid ssh host: {host!r}")
    return h


def normalize_remote_relpath(path: Any) -> str:
    """Normalize a remote path to a clean POSIX relative path.

    Rejects empty paths and ``..`` traversal; strips leading ``./`` and ``/`` and
    collapses duplicate slashes so ``./src//a.py`` and ``src/a.py`` share one key.
    """
    raw = str(path or "").strip().replace("\\", "/")
    if not raw:
        raise ValueError("remote path is required")
    parts: list[str] = []
    for seg in raw.split("/"):
        if seg in ("", "."):
            continue
        if seg == "..":
            raise ValueError(f"remote path escapes workdir: {path!r}")
        parts.append(seg)
    if not parts:
        raise ValueError(f"remote path is empty after normalization: {path!r}")
    return "/".join(parts)


def remote_claim_key(host: Any, relpath: Any) -> str:
    """Canonical SQLite claim key for one remote file: ``ssh://<host>/<relpath>``."""
    h = clean_host(host)
    rel = normalize_remote_relpath(relpath)
    return f"{REMOTE_CLAIM_SCHEME}://{h}/{rel}"


def remote_claim_keys(host: Any, relpaths: Any) -> list[str]:
    return [remote_claim_key(host, p) for p in (relpaths or []) if str(p or "").strip()]


def parse_remote_claim_key(key: Any) -> dict[str, str] | None:
    """Parse a canonical remote claim key (tolerates bus path normalization)."""
    s = str(key or "").strip().replace("\\", "/")
    if not s.lower().startswith(f"{REMOTE_CLAIM_SCHEME}:"):
        return None
    rest = s[len(REMOTE_CLAIM_SCHEME) + 1 :]
    rest = rest.lstrip("/")
    host, _, rel = rest.partition("/")
    if not host or not rel:
        return None
    try:
        rel_norm = normalize_remote_relpath(rel)
    except ValueError:
        rel_norm = rel
    return {"host": host, "relpath": rel_norm, "key": remote_claim_key(host, rel_norm)}


def is_remote_claim_key(key: Any) -> bool:
    return parse_remote_claim_key(key) is not None


def _host_and_workdir(remote: Any) -> tuple[str, str]:
    if isinstance(remote, dict):
        host = clean_host(remote.get("host"))
        workdir = str(remote.get("workdir") or "").strip()
        return host, workdir
    host = clean_host(remote)
    return host, ""


# --------------------------------------------------------------------------- #
# SSH ControlMaster options + session env
# --------------------------------------------------------------------------- #
def _clean_control_dir(control_dir: Any) -> str:
    raw = str(control_dir or "").strip()
    if not raw:
        return "~/.ssh"
    # Keep the option shell-word-safe: no whitespace (SWARM_SSH_OPTS is word-split by ssh).
    return raw.replace("\\", "/").replace(" ", "_")


def ssh_control_master_opts(
    host: Any = "",
    *,
    control_persist: Any = DEFAULT_CONTROL_PERSIST,
    control_dir: Any = "",
    user: Any = "",
    port: Any = None,
    identity_file: Any = "",
) -> str:
    """Build ``-o ControlMaster=auto -o ControlPath=... -o ControlPersist=...`` options."""
    if host:
        clean_host(host)
    persist = str(control_persist if control_persist is not None else DEFAULT_CONTROL_PERSIST).strip() or DEFAULT_CONTROL_PERSIST
    cdir = _clean_control_dir(control_dir).rstrip("/")
    control_path = f"{cdir}/hermes-swarm-%C"
    parts = [
        "-o",
        "ControlMaster=auto",
        "-o",
        f"ControlPath={control_path}",
        "-o",
        f"ControlPersist={persist}",
    ]
    if user:
        u = str(user).strip()
        if not _HOST_RE.match(u) or u.startswith("-"):
            raise ValueError(f"invalid ssh user: {user!r}")
        parts += ["-o", f"User={u}"]
    if port not in (None, ""):
        try:
            pnum = int(port)
        except (TypeError, ValueError):
            raise ValueError(f"invalid ssh port: {port!r}") from None
        if not (0 < pnum < 65536):
            raise ValueError(f"invalid ssh port: {port!r}")
        parts += ["-o", f"Port={pnum}"]
    if identity_file:
        ident = str(identity_file).strip().replace(" ", "_")
        parts += ["-o", f"IdentityFile={ident}"]
    return " ".join(parts)


def remote_session_env(
    remote: Any,
    *,
    control_persist: Any = None,
    control_dir: Any = "",
    user: Any = "",
    port: Any = None,
    identity_file: Any = "",
) -> dict[str, str]:
    """Environment values a lane needs to talk to *remote* with connection reuse."""
    if isinstance(remote, dict):
        host = clean_host(remote.get("host"))
        workdir = str(remote.get("workdir") or "").strip()
        persist = control_persist if control_persist is not None else remote.get("control_persist")
        user = user or str(remote.get("user") or "")
        port = port if port is not None else remote.get("port")
        identity_file = identity_file or str(remote.get("identity_file") or "")
    else:
        host, workdir = _host_and_workdir(remote)
        persist = control_persist
    opts = ssh_control_master_opts(
        host,
        control_persist=persist or DEFAULT_CONTROL_PERSIST,
        control_dir=control_dir,
        user=user,
        port=port,
        identity_file=identity_file,
    )
    out = {SSH_OPTS_ENV: opts, "SWARM_REMOTE_SSH_HOST": host}
    if workdir:
        out["SWARM_REMOTE_SSH_WORKDIR"] = workdir
    return out


def install_session_env(ctx_or_register: Any, resolver: Callable[[str], dict[str, str] | None]) -> dict[str, Any]:
    """Register ``SWARM_SSH_OPTS`` through ``ctx.register_session_env`` (bounded resolver)."""
    reg = getattr(ctx_or_register, "register_session_env", None)
    if not callable(reg):
        reg = ctx_or_register if callable(ctx_or_register) else None
    if reg is None:
        return {"registered": False, "names": list(SESSION_ENV_NAMES), "reason": "no register_session_env"}
    names = list(SESSION_ENV_NAMES)
    try:
        reg(names, resolver)
        return {"registered": True, "names": names, "reason": ""}
    except TypeError:
        pass
    except Exception as exc:  # noqa: BLE001 - host seam must never crash the caller
        return {"registered": False, "names": names, "reason": f"{type(exc).__name__}: {exc}"}
    try:
        reg(names=names, resolver=resolver)
        return {"registered": True, "names": names, "reason": ""}
    except Exception as exc:  # noqa: BLE001
        return {"registered": False, "names": names, "reason": f"{type(exc).__name__}: {exc}"}


def make_ssh_opts_resolver(remote: Any, *, control_dir: Any = "") -> Callable[[str], dict[str, str]]:
    """Resolver for ``register_session_env`` that returns the lane's SSH opts for any session."""
    env = remote_session_env(remote, control_dir=control_dir)

    def _resolve(session_id: str) -> dict[str, str]:
        return dict(env)

    return _resolve


# --------------------------------------------------------------------------- #
# SSH command construction + execution
# --------------------------------------------------------------------------- #
def _remote_inner_command(workdir: str, cmd: str) -> str:
    body = str(cmd or "").strip()
    if not body:
        raise ValueError("remote command is required")
    if workdir:
        return f"cd {shlex.quote(workdir)} && {body}"
    return body


def build_ssh_command(remote: Any, cmd: str, *, ssh_opts: Any = None, use_env_opts: bool = True) -> str:
    """Render ``ssh $SWARM_SSH_OPTS <host> 'cd <workdir> && <cmd>'``."""
    host, workdir = _host_and_workdir(remote)
    inner = _remote_inner_command(workdir, cmd)
    if ssh_opts is None:
        opts_txt = f"${SSH_OPTS_ENV}" if use_env_opts else ""
    elif isinstance(ssh_opts, (list, tuple)):
        opts_txt = " ".join(shlex.quote(str(x)) for x in ssh_opts if str(x))
    else:
        opts_txt = str(ssh_opts).strip()
    mid = f" {opts_txt} " if opts_txt else " "
    return f"ssh{mid}{host} {shlex.quote(inner)}"


def build_ssh_argv(remote: Any, cmd: str, *, ssh_opts_list: Any = None) -> list[str]:
    """Argv form of the SSH call: ``["ssh", *opts, host, "cd ... && cmd"]``."""
    host, workdir = _host_and_workdir(remote)
    inner = _remote_inner_command(workdir, cmd)
    opts = [str(x) for x in (ssh_opts_list or []) if str(x)]
    return ["ssh", *opts, host, inner]


def _coerce_result(res: Any) -> tuple[int, str, str]:
    if isinstance(res, dict):
        rc = res.get("returncode", res.get("return_code", res.get("rc", 0)))
        rc = int(rc if rc is not None else 0)
        return rc, str(res.get("stdout") or res.get("out") or ""), str(res.get("stderr") or res.get("err") or "")
    if isinstance(res, (tuple, list)):
        vals = list(res) + ["", ""]
        return int(vals[0] or 0), str(vals[1] or ""), str(vals[2] or "")
    rc = getattr(res, "returncode", 0)
    return int(rc if rc is not None else 0), str(getattr(res, "stdout", "") or ""), str(getattr(res, "stderr", "") or "")


def _default_runner(command: str, *, timeout: int = DEFAULT_SSH_TIMEOUT, env: dict[str, str] | None = None) -> Any:
    return subprocess.run(
        command,
        shell=True,
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
        errors="replace",
    )


def _call_runner(runner: Any, command: str, *, timeout: int, env: dict[str, str] | None) -> Any:
    fn = runner or _default_runner
    try:
        return fn(command, timeout=timeout, env=env)
    except TypeError:
        return fn(command)


def run_ssh(
    remote: Any,
    cmd: str,
    *,
    ssh_opts: Any = None,
    runner: Any = None,
    timeout: int = DEFAULT_SSH_TIMEOUT,
    env: dict[str, str] | None = None,
    use_env_opts: bool = True,
) -> dict[str, Any]:
    """Run one command over SSH through an injectable runner; never raises."""
    try:
        host, workdir = _host_and_workdir(remote)
        ssh_command = build_ssh_command(remote, cmd, ssh_opts=ssh_opts, use_env_opts=use_env_opts)
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "remote": True,
            "returncode": -1,
            "stdout": "",
            "stderr": str(exc),
            "error": str(exc),
            "host": str(remote.get("host") if isinstance(remote, dict) else remote),
            "workdir": "",
            "cmd": str(cmd or ""),
            "ssh_command": "",
        }
    run_env = None
    if env is not None:
        run_env = {str(k): str(v) for k, v in env.items()}
    try:
        raw = _call_runner(runner, ssh_command, timeout=int(timeout), env=run_env)
        rc, out, err = _coerce_result(raw)
    except subprocess.TimeoutExpired as exc:
        rc, out, err = 124, str(exc.stdout or ""), f"timeout after {timeout}s"
    except Exception as exc:  # noqa: BLE001
        rc, out, err = -1, "", f"{type(exc).__name__}: {exc}"
    return {
        "ok": rc == 0,
        "remote": True,
        "returncode": rc,
        "stdout": out,
        "stderr": err,
        "host": host,
        "workdir": workdir,
        "cmd": str(cmd or ""),
        "ssh_command": ssh_command,
        "duration_timeout_s": int(timeout),
    }


def run_evidence_cmd(
    remote: Any,
    evidence_cmd: str,
    *,
    ssh_opts: Any = None,
    runner: Any = None,
    timeout: int = DEFAULT_SSH_TIMEOUT,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Run an ``evidence_cmd`` remotely and return a verifier-ready evidence packet."""
    res = run_ssh(remote, evidence_cmd, ssh_opts=ssh_opts, runner=runner, timeout=timeout, env=env)
    res["evidence"] = True
    res["evidence_cmd"] = str(evidence_cmd or "")
    res["stdout_sha256"] = hashlib.sha256(str(res.get("stdout") or "").encode("utf-8", errors="replace")).hexdigest()
    res["captured_ts"] = time.time()
    return res


def capture_remote_diff(
    remote: Any,
    *,
    ssh_opts: Any = None,
    runner: Any = None,
    timeout: int = 120,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Capture remote ``git rev-parse HEAD`` + ``git diff`` in one SSH round trip."""
    cmd = f"git rev-parse HEAD && printf '\\n{_REMOTE_DIFF_MARKER}\\n' && git --no-pager diff --no-color"
    res = run_ssh(remote, cmd, ssh_opts=ssh_opts, runner=runner, timeout=timeout, env=env)
    out = str(res.get("stdout") or "")
    head = ""
    diff = ""
    if _REMOTE_DIFF_MARKER in out:
        head_part, _, diff = out.partition(_REMOTE_DIFF_MARKER)
        head = head_part.strip().splitlines()[-1].strip() if head_part.strip() else ""
        diff = diff.lstrip("\r\n")
    elif out.strip():
        head = out.strip().splitlines()[0].strip()
    return {
        "ok": bool(res.get("ok")) and bool(head),
        "remote": True,
        "host": res.get("host"),
        "workdir": res.get("workdir"),
        "head": head,
        "diff": diff,
        "diff_bytes": len(diff.encode("utf-8", errors="replace")),
        "diff_sha256": hashlib.sha256(diff.encode("utf-8", errors="replace")).hexdigest(),
        "returncode": res.get("returncode"),
        "stderr": res.get("stderr", ""),
    }


def capture_remote_checksums(
    remote: Any,
    relpaths: Any,
    *,
    ssh_opts: Any = None,
    runner: Any = None,
    timeout: int = 120,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Capture ``sha256sum`` of remote paths without a local checkout."""
    wanted: list[str] = []
    for p in relpaths or []:
        try:
            norm = normalize_remote_relpath(p)
        except ValueError:
            continue
        if norm not in wanted:
            wanted.append(norm)
    if not wanted:
        return {"ok": True, "remote": True, "checksums": {}, "missing": [], "command": ""}
    cmd = "sha256sum -- " + " ".join(shlex.quote(p) for p in wanted)
    res = run_ssh(remote, cmd, ssh_opts=ssh_opts, runner=runner, timeout=timeout, env=env)
    checksums: dict[str, str] = {}
    for line in str(res.get("stdout") or "").splitlines():
        m = _SHA256_LINE_RE.match(line.strip())
        if not m:
            continue
        digest, raw_path = m.group(1).lower(), m.group(2).strip()
        try:
            norm = normalize_remote_relpath(raw_path)
        except ValueError:
            norm = raw_path.replace("\\", "/").lstrip("./")
        checksums[norm] = digest
    missing = [p for p in wanted if p not in checksums]
    return {
        "ok": bool(res.get("ok")) and not missing,
        "remote": True,
        "host": res.get("host"),
        "workdir": res.get("workdir"),
        "checksums": checksums,
        "missing": missing,
        "returncode": res.get("returncode"),
        "stderr": res.get("stderr", ""),
        "command": cmd,
    }


def remote_evidence_packet(
    remote: Any,
    evidence_cmd: str,
    *,
    relpaths: Any = (),
    include_diff: bool = True,
    include_checksums: bool = True,
    ssh_opts: Any = None,
    runner: Any = None,
    timeout: int = DEFAULT_SSH_TIMEOUT,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Assemble the full remote verifier packet (evidence + diff + checksums)."""
    evidence = run_evidence_cmd(remote, evidence_cmd, ssh_opts=ssh_opts, runner=runner, timeout=timeout, env=env)
    diff = capture_remote_diff(remote, ssh_opts=ssh_opts, runner=runner, env=env) if include_diff else {"ok": True, "skipped": True}
    checks = (
        capture_remote_checksums(remote, relpaths, ssh_opts=ssh_opts, runner=runner, env=env)
        if include_checksums and relpaths
        else {"ok": True, "checksums": {}, "missing": [], "skipped": not bool(relpaths)}
    )
    ok = bool(evidence.get("ok")) and bool(diff.get("ok", True)) and bool(checks.get("ok", True))
    host, workdir = _host_and_workdir(remote)
    return {
        "kind": "remote_verifier_packet",
        "ok": ok,
        "remote": True,
        "local_git_required": False,
        "host": host,
        "workdir": workdir,
        "collected_ts": time.time(),
        "evidence": evidence,
        "diff": diff,
        "checksums": checks,
    }


def parse_benchmark_metric(stdout: str, *, metric: str | None = None, regex: str | None = None) -> dict[str, Any] | None:
    """Extract a numeric benchmark metric from command output."""
    text = str(stdout or "")
    if regex:
        try:
            m = re.search(regex, text, re.MULTILINE)
        except re.error:
            m = None
        if m:
            gd = m.groupdict()
            raw_val = gd.get("value") if gd.get("value") is not None else (m.group(1) if m.groups() else None)
            try:
                value = float(raw_val) if raw_val is not None else None
            except (TypeError, ValueError):
                value = None
            if value is not None:
                return {
                    "metric": str(gd.get("name") or metric or "metric"),
                    "value": value,
                    "unit": str(gd.get("unit") or ""),
                    "raw": m.group(0).strip(),
                }
    patterns: list[str] = []
    if metric:
        esc = re.escape(str(metric))
        patterns.append(rf"(?im)^\s*{esc}\s*[=:]\s*(?P<value>{_NUM})\s*(?P<unit>[^\s]*)\s*$")
        patterns.append(rf"(?im)\b{esc}\b\s*[=:]\s*(?P<value>{_NUM})\s*(?P<unit>[^\s]*)")
        patterns.append(rf"(?im)^\s*{esc}\s+(?P<value>{_NUM})\s*(?P<unit>.*?)\s*$")
    patterns.append(
        r"(?m)^\s*(?P<name>[A-Za-z_][\w.-]*)\s*[=:]\s*(?P<value>" + _NUM + r")\s*(?P<unit>[^\s]*)\s*$"
    )
    patterns.append(
        r"(?m)^\s*(?P<name>[A-Za-z_][\w.-]*)\s+(?P<value>" + _NUM + r")\s*(?P<unit>[A-Za-z%/µ][\w/%µ.-]*)\s*$"
    )
    for pat in patterns:
        try:
            m = re.search(pat, text)
        except re.error:
            continue
        if m:
            gd = m.groupdict()
            raw_val = gd.get("value")
            if raw_val is None:
                continue
            try:
                value = float(str(raw_val))
            except (TypeError, ValueError):
                continue
            name = metric or str(gd.get("name") or "metric")
            return {
                "metric": name,
                "value": value,
                "unit": str(gd.get("unit") or "").strip(),
                "raw": m.group(0).strip(),
            }
    return None


def run_benchmark(
    remote: Any,
    benchmark_cmd: str,
    *,
    metric: str | None = None,
    regex: str | None = None,
    target: float | None = None,
    direction: str = "lower",
    ssh_opts: Any = None,
    runner: Any = None,
    timeout: int = DEFAULT_SSH_TIMEOUT,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Run a benchmark over SSH and extract the numeric metric + optional target check."""
    res = run_ssh(remote, benchmark_cmd, ssh_opts=ssh_opts, runner=runner, timeout=timeout, env=env)
    parsed = parse_benchmark_metric(res.get("stdout", ""), metric=metric, regex=regex) if res.get("ok") else None
    out = dict(res)
    out["benchmark_cmd"] = str(benchmark_cmd or "")
    out["metric_found"] = parsed is not None
    if parsed:
        out.update(parsed)
    if target is not None:
        out["target"] = float(target)
        out["direction"] = "higher" if str(direction).lower().startswith("high") else "lower"
        if parsed:
            val = float(parsed["value"])
            out["meets_target"] = val >= float(target) if out["direction"] == "higher" else val <= float(target)
        else:
            out["meets_target"] = False
    out["ok"] = bool(res.get("ok")) and parsed is not None and bool(out.get("meets_target", True))
    return out


# --------------------------------------------------------------------------- #
# Remote path claims through the SQLite bus
# --------------------------------------------------------------------------- #
def _bus_claim(bus_mod: Any, conn: Any, scope_id: str, key: str, holder_session: str, ttl: int) -> dict[str, Any]:
    fn = getattr(bus_mod, "claim_acquire", None)
    if not callable(fn):
        fn = getattr(bus_mod, "claim_upsert", None)
    if not callable(fn):
        return {"ok": False, "error": "bus module has no claim_acquire", "error_code": "no_bus"}
    return fn(conn, scope_id, key, holder_session, ttl=ttl)


def acquire_remote_claim(
    bus_mod: Any,
    conn: Any,
    scope_id: str,
    remote: Any,
    relpath: Any,
    holder_session: str,
    *,
    ttl: int = 900,
) -> dict[str, Any]:
    """Acquire a SQLite path claim on the canonical ``(ssh_host, remote_relpath)`` key."""
    try:
        host = clean_host(remote.get("host") if isinstance(remote, dict) else remote)
        rel = normalize_remote_relpath(relpath)
        key = remote_claim_key(host, rel)
    except ValueError as exc:
        return {"ok": False, "error": str(exc), "error_code": "invalid_remote_path"}
    res = _bus_claim(bus_mod, conn, scope_id, key, holder_session, int(ttl))
    if not isinstance(res, dict):
        res = {"ok": bool(res)}
    out = dict(res)
    out.update({"remote_claim": True, "ssh_host": host, "remote_relpath": rel, "key": key, "holder": out.get("holder") or holder_session})
    if not out.get("ok"):
        if not out.get("error_code"):
            conflict_markers = ("conflict_item", "conflict_scope_id", "held_by", "holder_session")
            out["error_code"] = "conflict" if any(k in out for k in conflict_markers) else "claim_failed"
        if not out.get("error"):
            out["error"] = (
                f"remote path {rel!r} on {host} is already claimed"
                if out["error_code"] == "conflict"
                else "remote claim failed"
            )
    return out


def release_remote_claim(
    bus_mod: Any,
    conn: Any,
    scope_id: str,
    remote: Any,
    relpath: Any,
    holder_session: str,
) -> dict[str, Any]:
    """Release the canonical remote path claim held by *holder_session*."""
    try:
        host = clean_host(remote.get("host") if isinstance(remote, dict) else remote)
        rel = normalize_remote_relpath(relpath)
        key = remote_claim_key(host, rel)
    except ValueError as exc:
        return {"ok": False, "error": str(exc), "error_code": "invalid_remote_path"}
    fn = getattr(bus_mod, "claim_release", None)
    if not callable(fn):
        return {"ok": False, "error": "bus module has no claim_release", "error_code": "no_bus"}
    res = fn(conn, scope_id, key, holder_session)
    out = dict(res) if isinstance(res, dict) else {"ok": bool(res)}
    out.update({"remote_claim": True, "ssh_host": host, "remote_relpath": rel, "key": key})
    return out


def list_remote_claims(bus_mod: Any, conn: Any, scope_id: str, *, holder_session: str = "") -> list[dict[str, Any]]:
    """Active remote-file claims in a scope, with parsed host/relpath fields."""
    fn = getattr(bus_mod, "claim_list", None)
    if not callable(fn):
        return []
    try:
        rows = fn(conn, scope_id, holder_session=holder_session)
    except TypeError:
        rows = fn(conn, scope_id, holder_session)
    out: list[dict[str, Any]] = []
    for row in rows or []:
        item = str(row.get("item") or row.get("raw_item") or "")
        parsed = parse_remote_claim_key(item)
        if not parsed:
            continue
        rec = dict(row)
        rec.update(parsed)
        rec["remote_claim"] = True
        out.append(rec)
    return out


def remote_claim_conflicts(
    bus_mod: Any,
    conn: Any,
    scope_id: str,
    remote: Any,
    relpaths: Any,
    holder_session: str = "",
) -> list[dict[str, Any]]:
    """List live claims that overlap the given remote paths for *remote*."""
    try:
        host = clean_host(remote.get("host") if isinstance(remote, dict) else remote)
        keys = [remote_claim_key(host, p) for p in relpaths or [] if str(p or "").strip()]
    except ValueError:
        return []
    if not keys:
        return []
    fn = getattr(bus_mod, "claim_conflicts_prefix", None)
    if callable(fn):
        try:
            return list(fn(conn, scope_id, holder_session, keys) or [])
        except Exception:  # noqa: BLE001
            pass
    active = list_remote_claims(bus_mod, conn, scope_id)
    wanted = set(keys)
    return [c for c in active if str(c.get("holder_session") or "") != holder_session and str(c.get("key") or c.get("item")) in wanted]


def dump_remote_evidence_json(packet: dict[str, Any], path: str | os.PathLike[str] | None = None) -> str:
    """Serialize a verifier packet as stable JSON (optionally write it to *path*)."""
    text = json.dumps(packet, indent=2, sort_keys=True, ensure_ascii=False)
    if path:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(p)
    return text
