"""Minimal configuration and single-source concurrency reader for hermes-swarm."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from hermes_sdk import Services

PLUGIN_ID = "hermes-swarm"
DEFAULT_MAX_CONCURRENT_CHILDREN = 10
WORKSPACE_MODES: tuple[str, ...] = (
    "auto",
    "git_worktree",
    "shared_scoped",
    "isolated_copy",
    "remote_scoped",
)
_FALLBACK_VERSION = "0.0.0-unknown"
_YAML_VERSION_RE = re.compile(r'^\s*version:\s*["\']?([^"\'\r\n#]+)["\']?', re.MULTILINE)
_DELEGATION_HEADER_RE = re.compile(r"^delegation:(?P<rest>.*)$")
_MAX_CHILDREN_KEY_RE = re.compile(r"^max_concurrent_children:\s*(?P<val>.*)$")
_INLINE_MAX_CHILDREN_RE = re.compile(r"\bmax_concurrent_children:\s*[\"']?([0-9]+)[\"']?")


def read_plugin_version(plugin_root: Path | None = None) -> str:
    """Read the canonical plugin version from plugin.yaml without hardcoding literals."""
    root = plugin_root or Path(__file__).resolve().parent
    manifest = root / "plugin.yaml"
    try:
        text = manifest.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return _FALLBACK_VERSION
    match = _YAML_VERSION_RE.search(text)
    if not match:
        return _FALLBACK_VERSION
    value = match.group(1).strip()
    return value or _FALLBACK_VERSION


def _positive_int(value: Any, default: int, minimum: int = 1) -> int:
    if isinstance(value, bool):
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return parsed if parsed >= minimum else default


def _bool_value(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"true", "1", "yes", "on"}:
            return True
        if lowered in {"false", "0", "no", "off"}:
            return False
    return default


def _normalize_role_routes(raw: Any) -> dict[str, str]:
    if not isinstance(raw, Mapping):
        return {}
    normalized: dict[str, str] = {}
    for role, route in raw.items():
        if not isinstance(role, str) or not isinstance(route, str):
            continue
        clean_role = role.strip().lower()
        clean_route = route.strip()
        if clean_role and clean_route:
            normalized[clean_role] = clean_route
    return normalized


def _parse_delegation_max_children_yaml(text: str) -> int | None:
    """Indentation-aware scanner for delegation.max_concurrent_children skipping blanks/comments."""
    in_delegation = False
    child_indent: int | None = None
    for raw_line in text.splitlines():
        line = raw_line.lstrip("\ufeff")
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" \t"))
        if not in_delegation:
            if indent == 0:
                header_match = _DELEGATION_HEADER_RE.match(line)
                if header_match:
                    rest = header_match.group("rest").split("#", 1)[0].strip()
                    if rest.startswith("{"):
                        inline = _INLINE_MAX_CHILDREN_RE.search(rest)
                        if inline:
                            parsed = _positive_int(inline.group(1), 0, minimum=1)
                            return parsed if parsed >= 1 else None
                        return None
                    if not rest:
                        in_delegation = True
                        child_indent = None
            continue
        if indent == 0:
            break
        if child_indent is None:
            child_indent = indent
        if indent != child_indent:
            continue
        val_match = _MAX_CHILDREN_KEY_RE.match(stripped)
        if val_match:
            raw_val = val_match.group("val").split("#", 1)[0].strip().strip("\"'")
            parsed = _positive_int(raw_val, 0, minimum=1)
            return parsed if parsed >= 1 else None
    return None


def _read_profile_delegation_max_children(profile_home: Path) -> int | None:
    """Read only the scalar delegation.max_concurrent_children integer from profile config.yaml."""
    cfg_path = profile_home / "config.yaml"
    try:
        if not cfg_path.is_file():
            return None
        text = cfg_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    return _parse_delegation_max_children_yaml(text)


def resolve_max_concurrent_children(services: Services | None) -> tuple[int, str]:
    """Resolve M = delegation.max_concurrent_children from Hermes config as single source of truth."""
    if services is None:
        return DEFAULT_MAX_CONCURRENT_CHILDREN, "hermes_default"

    # 1. HostSettings (if host exposes delegation.max_concurrent_children)
    try:
        host_val = services.host_settings.get("delegation.max_concurrent_children")
        parsed = _positive_int(host_val, 0, minimum=1)
        if parsed >= 1:
            return parsed, "host_settings"
    except (ValueError, RuntimeError, AttributeError, TypeError):
        pass

    # 2. Backends delegation config / section (when exposed by host or test fake)
    for method_name, source_label in (
        ("config", "delegation_backend_config"),
        ("section", "delegation_section"),
    ):
        try:
            fn = getattr(services.backends, method_name, None)
            if callable(fn):
                block = fn("delegation")
                if isinstance(block, Mapping):
                    parsed = _positive_int(block.get("max_concurrent_children"), 0, minimum=1)
                    if parsed >= 1:
                        return parsed, source_label
        except (ValueError, RuntimeError, AttributeError, TypeError):
            pass

    # 3. Profile config.yaml delegation.max_concurrent_children scalar
    try:
        profile_home = services.profile_home
        if isinstance(profile_home, Path):
            from_profile = _read_profile_delegation_max_children(profile_home)
            if from_profile is not None:
                return from_profile, "profile_config"
    except (ValueError, RuntimeError, AttributeError, TypeError):
        pass

    # 4. Plugin settings fallback (for explicit test overrides / offline hosts)
    for key in ("delegation.max_concurrent_children", "max_concurrent_children"):
        try:
            setting_val = services.settings.get(key)
            parsed = _positive_int(setting_val, 0, minimum=1)
            if parsed >= 1:
                return parsed, "plugin_settings"
        except (ValueError, RuntimeError, AttributeError, TypeError):
            pass

    return DEFAULT_MAX_CONCURRENT_CHILDREN, "hermes_default"


@dataclass(frozen=True, slots=True)
class SwarmConfig:
    """Minimal zero-config runtime settings for hermes-swarm."""

    workspace_mode: str = "auto"
    role_routes: dict[str, str] = field(default_factory=dict)
    fallback_to_default_route: bool = True
    max_swarm_depth: int = 2
    max_total_packets_per_run: int = 64
    packet_timeout_s: int = 600
    max_stored_runs: int = 25
    max_concurrent_children: int = DEFAULT_MAX_CONCURRENT_CHILDREN
    concurrency_source: str = "hermes_default"
    terminal_backend: str = "local"

    def to_dict(self) -> dict[str, Any]:
        return {
            "workspace_mode": self.workspace_mode,
            "role_routes": dict(self.role_routes),
            "fallback_to_default_route": self.fallback_to_default_route,
            "max_swarm_depth": self.max_swarm_depth,
            "max_total_packets_per_run": self.max_total_packets_per_run,
            "packet_timeout_s": self.packet_timeout_s,
            "max_stored_runs": self.max_stored_runs,
            "max_concurrent_children": self.max_concurrent_children,
            "concurrency_source": self.concurrency_source,
            "terminal_backend": self.terminal_backend,
        }


def _resolve_terminal_backend(services: Services | None) -> str:
    if services is None:
        return "local"
    try:
        raw = services.host_settings.get("terminal.backend")
        val = str(raw or "local").strip().lower()
        return val or "local"
    except (ValueError, RuntimeError, AttributeError, TypeError):
        return "local"


def load_config(services: Services | None) -> SwarmConfig:
    """Load validated SwarmConfig from hermes_sdk Services."""

    def _get(key: str, default: Any) -> Any:
        if services is None:
            return default
        try:
            value = services.settings.get(key, default)
            return default if value is None else value
        except (ValueError, RuntimeError, AttributeError, TypeError):
            return default

    raw_ws = str(_get("workspace_mode", "auto") or "auto").strip().lower()
    workspace_mode = raw_ws if raw_ws in WORKSPACE_MODES else "auto"
    role_routes = _normalize_role_routes(_get("role_routes", {}))
    fallback = _bool_value(_get("fallback_to_default_route", True), True)
    max_depth = _positive_int(_get("max_swarm_depth", 2), 2, minimum=1)
    max_packets = _positive_int(_get("max_total_packets_per_run", 64), 64, minimum=1)
    packet_timeout = _positive_int(_get("packet_timeout_s", 600), 600, minimum=10)
    max_stored = _positive_int(_get("max_stored_runs", 25), 25, minimum=1)
    max_children, source = resolve_max_concurrent_children(services)
    terminal_backend = _resolve_terminal_backend(services)

    return SwarmConfig(
        workspace_mode=workspace_mode,
        role_routes=role_routes,
        fallback_to_default_route=fallback,
        max_swarm_depth=max_depth,
        max_total_packets_per_run=max_packets,
        packet_timeout_s=packet_timeout,
        max_stored_runs=max_stored,
        max_concurrent_children=max_children,
        concurrency_source=source,
        terminal_backend=terminal_backend,
    )
