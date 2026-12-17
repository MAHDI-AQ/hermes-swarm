"""Sandbox burst backend selection: ``auto | local | docker | ssh | modal | daytona | vercel``.

Wave 28.21A. Pure capability probing — PATH lookups and local module availability only,
no network call, no subprocess spawn and no credential value is ever read or returned.
``auto`` picks the first available backend in priority order and records why; an explicit
backend that is unavailable fails loudly instead of silently downgrading.
"""

from __future__ import annotations

import importlib.util
import shutil
import sys
from typing import Any, Callable, Mapping

__all__ = [
    "SANDBOX_BACKENDS",
    "AUTO_PRIORITY",
    "CONFIG_KEY",
    "probe_backends",
    "select_backend",
    "burst_plan",
]

CONFIG_KEY = "sandbox_backend"
SANDBOX_BACKENDS: tuple[str, ...] = ("auto", "local", "docker", "ssh", "modal", "daytona", "vercel")
#: ``auto`` preference: always-available local first, then container/remote backends.
AUTO_PRIORITY: tuple[str, ...] = ("local", "docker", "ssh", "modal", "daytona", "vercel")
_REMOTE_MODULES = {"modal": "modal", "daytona": "daytona", "vercel": "vercel"}


def _config_get(config: Any, key: str, default: Any = None) -> Any:
    if isinstance(config, Mapping):
        if key in config:
            return config[key]
        sandbox = config.get("sandbox")
        if isinstance(sandbox, Mapping) and key in sandbox:
            return sandbox[key]
    return default


def probe_backends(
    config: Any = None,
    *,
    which: Callable[[str], Any] = shutil.which,
    find_spec: Callable[[str], Any] | None = None,
) -> dict[str, dict[str, Any]]:
    """Availability of each backend: ``{backend: {available, detail, source}}``."""
    spec_fn = find_spec or importlib.util.find_spec

    def _which(name: str) -> str:
        try:
            return str(which(name) or "")
        except Exception:
            return ""

    def _has_module(name: str) -> bool:
        try:
            return spec_fn(name) is not None
        except Exception:
            return False

    out: dict[str, dict[str, Any]] = {}
    out["local"] = {"available": True, "source": "host", "detail": f"host platform {sys.platform}"}

    docker_bin = _which("docker")
    out["docker"] = {
        "available": bool(docker_bin),
        "source": "path",
        "detail": docker_bin or "docker CLI not on PATH",
    }

    ssh_bin = _which("ssh")
    ssh_host = str(
        _config_get(config, "ssh_host", "")
        or _config_get(config, "sandbox_ssh_host", "")
        or ""
    ).strip()
    out["ssh"] = {
        "available": bool(ssh_bin and ssh_host),
        "source": "path",
        "detail": (
            f"ssh={ssh_bin}, host={ssh_host}"
            if ssh_bin and ssh_host
            else ("ssh CLI found but no ssh_host configured" if ssh_bin else "ssh CLI not on PATH")
        ),
    }

    for backend in ("modal", "daytona", "vercel"):
        binary = _which(backend)
        module_ok = _has_module(_REMOTE_MODULES[backend])
        out[backend] = {
            "available": bool(binary or module_ok),
            "source": "path" if binary else ("module" if module_ok else ""),
            "detail": binary or (f"{_REMOTE_MODULES[backend]} module importable" if module_ok else f"{backend} CLI/module not found"),
        }
    return out


def select_backend(
    requested: Any = "auto",
    *,
    config: Any = None,
    probes: Mapping[str, Mapping[str, Any]] | None = None,
    which: Callable[[str], Any] = shutil.which,
    find_spec: Callable[[str], Any] | None = None,
) -> dict[str, Any]:
    """Resolve a backend request into a plan; explicit unavailable backends are refusals."""
    req = str(requested or "auto").strip().lower()
    if not req:
        req = "auto"
    if req not in SANDBOX_BACKENDS:
        return {
            "ok": False,
            "requested": req,
            "backend": "",
            "error": f"unknown sandbox backend {req!r}",
            "error_code": "invalid_backend",
            "choices": list(SANDBOX_BACKENDS),
        }
    table = dict(probes) if probes is not None else probe_backends(config, which=which, find_spec=find_spec)
    availability = {b: bool((table.get(b) or {}).get("available")) for b in AUTO_PRIORITY}
    if req != "auto":
        available = availability.get(req, False)
        detail = str((table.get(req) or {}).get("detail") or "")
        return {
            "ok": available,
            "requested": req,
            "backend": req if available else "",
            "available": available,
            "fallback": False,
            "reason": detail if detail else ("available" if available else "backend unavailable"),
            "error": "" if available else f"sandbox backend {req!r} is unavailable",
            "error_code": "" if available else "backend_unavailable",
            "availability": availability,
        }
    for backend in AUTO_PRIORITY:
        if availability.get(backend):
            detail = str((table.get(backend) or {}).get("detail") or "")
            return {
                "ok": True,
                "requested": "auto",
                "backend": backend,
                "available": True,
                "fallback": backend != "local",
                "reason": detail or "auto-selected",
                "error": "",
                "error_code": "",
                "availability": availability,
            }
    return {
        "ok": False,
        "requested": "auto",
        "backend": "",
        "available": False,
        "fallback": False,
        "reason": "no sandbox backend available",
        "error": "no sandbox backend available",
        "error_code": "backend_unavailable",
        "availability": availability,
    }


def burst_plan(
    requested: Any = "auto",
    *,
    count: int = 1,
    config: Any = None,
    probes: Mapping[str, Mapping[str, Any]] | None = None,
    which: Callable[[str], Any] = shutil.which,
    find_spec: Callable[[str], Any] | None = None,
) -> dict[str, Any]:
    """Plan ``count`` burst slots on the selected backend (clamped 1..64)."""
    try:
        n = max(1, min(64, int(count or 1)))
    except (TypeError, ValueError):
        return {"ok": False, "error": "count must be an integer", "error_code": "invalid_count", "slots": []}
    plan = select_backend(requested, config=config, probes=probes, which=which, find_spec=find_spec)
    if not plan.get("ok"):
        return {**plan, "count": n, "slots": []}
    backend = str(plan["backend"])
    plan.update(
        {
            "count": n,
            "slots": [
                {"index": i, "backend": backend, "isolated": backend != "local", "profile": f"{backend}-{i}"}
                for i in range(n)
            ],
        }
    )
    return plan
