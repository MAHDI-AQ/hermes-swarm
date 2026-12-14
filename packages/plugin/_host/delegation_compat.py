"""Reuse Hermes ``advanced-delegation`` routes/profiles without competing with it (Wave 28.2B).

The official ``advanced-delegation`` companion plugin owns ``delegation.backend`` and the
``delegation.backends.{model_map,profile_routes}`` blocks.  This module never registers a
``DelegationProvider`` — it only *reads* those blocks (through ``ctx.delegation_backends`` or
``hermes_cli.config.load_config_readonly``), resolves named routes/profiles for swarm seats,
and lets a seat bind directly through ``route=`` / ``profile_route=``.

Secret keys (``api_key``, tokens, …) are never returned from snapshots, text output, or the
routing ledger.  A seat builder that needs a route credential asks for it explicitly with
``include_secrets=True``; the normal read surface stays redacted.

Public surface
--------------
Config     ``load_host_config``, ``delegation_snapshot``, ``list_backends``
Routes     ``resolve_route``, ``resolve_profile_route``, ``resolve_seat_binding``
Ledger     ``routing_ledger_path``, ``read_routing_ledger``, ``active_routes_snapshot``
Display    ``format_routes_text``, ``DELEGATION_CONFIG_COMMAND``
Spawn      ``install_spawn_bridge``, ``wrap_hive_spawn``, ``wrap_spawn_step``
"""

from __future__ import annotations

import contextlib
import contextvars
import importlib
import json
import os
import re
import sys
import threading
from pathlib import Path
from typing import Any, Mapping

try:  # package import (installed plugin / test kit)
    from . import sdk_compat as _sdk_compat
except Exception:  # pragma: no cover - flat/bare load
    _sdk_compat = None

__all__ = [
    "DELEGATION_CONFIG_COMMAND",
    "active_routes_snapshot",
    "delegation_snapshot",
    "extract_bind_args",
    "format_routes_text",
    "install_spawn_bridge",
    "list_backends",
    "load_host_config",
    "read_routing_ledger",
    "reset_for_tests",
    "resolve_profile_route",
    "resolve_route",
    "resolve_seat_binding",
    "routing_ledger_path",
    "wrap_hive_spawn",
    "wrap_spawn_step",
]

DELEGATION_CONFIG_COMMAND = "hermes delegation config"

_SECRET_TOKENS = ("api_key", "apikey", "token", "secret", "password", "authorization", "auth_key")
_OPTION_PUBLIC_KEYS = (
    "name",
    "description",
    "label",
    "provider",
    "model",
    "base_url",
    "api_mode",
    "scheme",
    "presets",
    "reasoning_effort",
    "service_tier",
    "fallback_providers",
    "request_overrides",
    "daybreak",
    "profile",
)
_PROFILE_PUBLIC_KEYS = ("name", "description", "label", "profile")


# ── host seams ────────────────────────────────────────────────────────────────
def _is_secret_key(key: Any) -> bool:
    low = str(key or "").strip().lower()
    if not low:
        return False
    if low in _SECRET_TOKENS:
        return True
    return any(low.endswith(f"_{tok}") or low.startswith(f"{tok}_") for tok in _SECRET_TOKENS)


def redact_secrets(value: Any) -> Any:
    """Return a copy with credential-looking leaves masked (never raw secret values)."""
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for key, item in value.items():
            if _is_secret_key(key) and item not in (None, ""):
                out[str(key)] = "«redacted»"
            else:
                out[str(key)] = redact_secrets(item)
        return out
    if isinstance(value, (list, tuple)):
        return [redact_secrets(item) for item in value]
    return value


def load_host_config() -> dict[str, Any]:
    """Read the active host config with ``load_config_readonly()`` (never raises)."""
    fn = None
    try:
        mod = importlib.import_module("hermes_cli.config")
        fn = getattr(mod, "load_config_readonly", None)
    except Exception:
        fn = None
    if callable(fn):
        try:
            data = fn()
            if isinstance(data, Mapping):
                return dict(data)
        except Exception:
            pass
    return {}


def _delegation_section(config: Any) -> dict[str, Any]:
    if not isinstance(config, Mapping):
        return {}
    section = config.get("delegation")
    if isinstance(section, Mapping):
        return dict(section)
    # Accept a delegation-only block passed by callers/tests.
    if any(k in config for k in ("backends", "model_map", "profile_routes", "backend")):
        return dict(config)
    return {}


def _mapping(parent: Any, key: str) -> dict[str, Any]:
    val = parent.get(key) if isinstance(parent, Mapping) else None
    return dict(val) if isinstance(val, Mapping) else {}


def _host_backends(ctx: Any = None) -> list[dict[str, Any]]:
    """Read registered delegation backends via the public facade, else host module."""
    raw: Any = None
    if ctx is not None:
        facade = getattr(ctx, "delegation_backends", None)
        lister = getattr(facade, "list_backends", None) if facade is not None else None
        if callable(lister):
            try:
                raw = lister()
            except Exception:
                raw = None
    if raw is None:
        try:
            mod = importlib.import_module("agent.delegation_backends")
            lister = getattr(mod, "list_backends", None)
            if callable(lister):
                raw = lister()
        except Exception:
            raw = None
    out: list[dict[str, Any]] = []
    if not isinstance(raw, (list, tuple)):
        return out
    for item in raw:
        if isinstance(item, Mapping):
            name = str(item.get("name") or "").strip()
            label = str(item.get("label") or name).strip()
            desc = str(item.get("description") or "").strip()
            available = bool(item.get("available", True))
            reason = str(item.get("reason") or "").strip()
            keys = item.get("route_keys") or ()
        else:
            name = str(getattr(item, "name", "") or "").strip()
            label = str(getattr(item, "label", name) or name).strip()
            desc = str(getattr(item, "description", "") or "").strip()
            available = bool(getattr(item, "available", True))
            reason = str(getattr(item, "reason", "") or "").strip()
            keys = getattr(item, "route_keys", ()) or ()
        if not name:
            continue
        out.append(
            {
                "name": name,
                "label": label,
                "description": desc,
                "available": available,
                "reason": reason,
                "route_keys": [str(k) for k in keys if isinstance(k, str) and k.strip()],
            }
        )
    return out


def _clean_option(entry: Mapping[str, Any]) -> dict[str, Any]:
    """One model_map option with secret values removed."""
    row: dict[str, Any] = {}
    for key in _OPTION_PUBLIC_KEYS:
        if key not in entry or entry.get(key) in (None, ""):
            continue
        row[key] = redact_secrets(entry.get(key))
    if "name" not in row:
        row["name"] = str(entry.get("name") or "").strip()
    if entry.get("api_key") or entry.get("has_api_key"):
        row["has_api_key"] = True
    return row


def _clean_profile(entry: Mapping[str, Any]) -> dict[str, Any]:
    row: dict[str, Any] = {}
    for key in _PROFILE_PUBLIC_KEYS:
        if key not in entry or entry.get(key) in (None, ""):
            continue
        row[key] = redact_secrets(entry.get(key))
    if "name" not in row:
        row["name"] = str(entry.get("name") or entry.get("profile") or "").strip()
    return row


def delegation_snapshot(ctx: Any = None, *, config: Any = None) -> dict[str, Any]:
    """Read-only snapshot of the active advanced-delegation configuration (no secrets)."""
    cfg = config if isinstance(config, Mapping) else load_host_config()
    delegation = _delegation_section(cfg)
    blocks = _mapping(delegation, "backends")
    model_map = _mapping(blocks, "model_map")
    profile_routes = _mapping(blocks, "profile_routes")
    options_raw = model_map.get("options")
    options = [
        _clean_option(entry)
        for entry in (options_raw if isinstance(options_raw, list) else [])
        if isinstance(entry, Mapping) and str(entry.get("name") or "").strip()
    ]
    profiles_raw = profile_routes.get("profiles")
    profiles = [
        _clean_profile(entry)
        for entry in (profiles_raw if isinstance(profiles_raw, list) else [])
        if isinstance(entry, Mapping) and str(entry.get("name") or entry.get("profile") or "").strip()
    ]
    active = str(delegation.get("backend") or "default").strip() or "default"
    return {
        "ok": True,
        "active_backend": active,
        "backends": _host_backends(ctx),
        "model_map": {
            "options": options,
            "default": str(model_map.get("default") or "").strip(),
        },
        "profile_routes": {
            "profiles": profiles,
            "default": str(profile_routes.get("default") or "").strip(),
        },
        "delegation_config_command": DELEGATION_CONFIG_COMMAND,
    }


def list_backends(ctx: Any = None) -> list[dict[str, Any]]:
    """Public backend list, safe to call from any context."""
    return _host_backends(ctx)


# ── route/profile resolution ──────────────────────────────────────────────────
def _raw_options(cfg: Mapping[str, Any]) -> list[dict[str, Any]]:
    delegation = _delegation_section(cfg)
    blocks = _mapping(delegation, "backends")
    model_map = _mapping(blocks, "model_map")
    raw = model_map.get("options")
    return [dict(e) for e in (raw if isinstance(raw, list) else []) if isinstance(e, Mapping)]


def _raw_profiles(cfg: Mapping[str, Any]) -> list[dict[str, Any]]:
    delegation = _delegation_section(cfg)
    blocks = _mapping(delegation, "backends")
    profile_routes = _mapping(blocks, "profile_routes")
    raw = profile_routes.get("profiles")
    return [dict(e) for e in (raw if isinstance(raw, list) else []) if isinstance(e, Mapping)]


def resolve_route(
    route: str,
    *,
    ctx: Any = None,
    config: Any = None,
    include_secrets: bool = False,
) -> dict[str, Any]:
    """Resolve one named ``model_map`` route to a child-route spec."""
    name = str(route or "").strip()
    if not name:
        return {"ok": False, "kind": "route", "route": "", "error": "route name is empty"}
    cfg = config if isinstance(config, Mapping) else load_host_config()
    options = _raw_options(cfg)
    picked: dict[str, Any] | None = None
    for entry in options:
        if str(entry.get("name") or "").strip() == name:
            picked = entry
            break
    if picked is None:
        low = name.lower()
        for entry in options:
            if str(entry.get("name") or "").strip().lower() == low:
                picked = entry
                break
    if picked is None:
        available = [str(e.get("name") or "").strip() for e in options if str(e.get("name") or "").strip()]
        return {
            "ok": False,
            "kind": "route",
            "route": name,
            "error": f"route {name!r} is not configured in delegation.backends.model_map.options",
            "available_routes": available,
        }
    spec: dict[str, Any] = {}
    for key, value in picked.items():
        if key in ("name", "description", "original_name") or value in (None, ""):
            continue
        if _is_secret_key(key):
            if include_secrets and key == "api_key":
                spec[key] = str(value)
            continue
        spec[key] = redact_secrets(value)
    out: dict[str, Any] = {
        "ok": True,
        "kind": "route",
        "route": str(picked.get("name") or name).strip(),
        "profile_route": "",
        "label": str(picked.get("label") or picked.get("name") or name).strip(),
        "description": str(picked.get("description") or "").strip(),
        "model": str(picked.get("model") or "").strip() or None,
        "provider": str(picked.get("provider") or "").strip() or None,
        "base_url": str(picked.get("base_url") or "").strip() or None,
        "reasoning_effort": str(picked.get("reasoning_effort") or "").strip().lower() or None,
        "service_tier": str(picked.get("service_tier") or "").strip() or None,
        "api_mode": str(picked.get("api_mode") or "").strip().lower() or None,
        "fallback_providers": picked.get("fallback_providers") if isinstance(picked.get("fallback_providers"), list) else None,
        "request_overrides": dict(picked.get("request_overrides")) if isinstance(picked.get("request_overrides"), Mapping) else None,
        "has_api_key": bool(picked.get("api_key")),
        "spec": spec,
    }
    if include_secrets and picked.get("api_key"):
        out["api_key"] = str(picked.get("api_key"))
    return out


def _profile_home(name: str) -> Path | None:
    try:
        mod = importlib.import_module("hermes_cli.profiles")
        fn = getattr(mod, "get_profile_dir", None)
        if callable(fn):
            return Path(fn(name))
    except Exception:
        pass
    home = None
    if _sdk_compat is not None:
        with contextlib.suppress(Exception):
            home = _sdk_compat.hermes_home()
    if home is None:
        raw = str(os.environ.get("HERMES_HOME") or "").strip()
        home = Path(raw) if raw else None
    if home is None:
        return None
    canon = str(name or "").strip().lower()
    if canon in ("", "default"):
        return Path(home)
    return Path(home) / "profiles" / canon


def _read_profile_model(profile_home: Path | None) -> tuple[str | None, str | None]:
    if profile_home is None:
        return None, None
    try:
        mod = importlib.import_module("hermes_cli.profiles")
        fn = getattr(mod, "_read_config_model", None)
        if callable(fn):
            model, provider = fn(profile_home)
            return (str(model or "").strip() or None, str(provider or "").strip() or None)
    except Exception:
        pass
    cfg_path = Path(profile_home) / "config.yaml"
    if not cfg_path.is_file():
        return None, None
    data: Any = {}
    try:
        if _sdk_compat is not None and _sdk_compat.yaml_available():
            data = _sdk_compat.yaml_safe_load(cfg_path.read_text(encoding="utf-8", errors="replace")) or {}
        else:
            import yaml  # type: ignore[import-untyped]

            data = yaml.safe_load(cfg_path.read_text(encoding="utf-8", errors="replace")) or {}
    except Exception:
        data = {}
    if not isinstance(data, Mapping) or not data:
        try:
            data = _simple_yaml_load(cfg_path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            data = {}
    model_cfg = data.get("model") if isinstance(data, Mapping) else None
    if isinstance(model_cfg, str):
        return model_cfg.strip() or None, None
    if isinstance(model_cfg, Mapping):
        return (
            str(model_cfg.get("default") or model_cfg.get("model") or "").strip() or None,
            str(model_cfg.get("provider") or "").strip() or None,
        )
    return None, None


def resolve_profile_route(
    profile_name: str,
    *,
    ctx: Any = None,
    config: Any = None,
    include_secrets: bool = False,
) -> dict[str, Any]:
    """Resolve one named ``profile_routes.profiles`` profile route (no secret exposure)."""
    name = str(profile_name or "").strip()
    if not name:
        return {"ok": False, "kind": "profile_route", "profile_route": "", "error": "profile_route name is empty"}
    cfg = config if isinstance(config, Mapping) else load_host_config()
    profiles = _raw_profiles(cfg)
    picked: dict[str, Any] | None = None
    for entry in profiles:
        if str(entry.get("name") or entry.get("profile") or "").strip() == name:
            picked = entry
            break
    if picked is None:
        low = name.lower()
        for entry in profiles:
            if str(entry.get("name") or entry.get("profile") or "").strip().lower() == low:
                picked = entry
                break
    if picked is None:
        available = [str(e.get("name") or e.get("profile") or "").strip() for e in profiles]
        return {
            "ok": False,
            "kind": "profile_route",
            "profile_route": name,
            "error": f"profile route {name!r} is not listed in delegation.backends.profile_routes.profiles",
            "available_profiles": [p for p in available if p],
        }
    home = _profile_home(name)
    model, provider = _read_profile_model(home)
    return {
        "ok": True,
        "kind": "profile_route",
        "route": "",
        "profile_route": str(picked.get("name") or picked.get("profile") or name).strip(),
        "profile": str(picked.get("name") or picked.get("profile") or name).strip(),
        "label": str(picked.get("label") or picked.get("name") or name).strip(),
        "description": str(picked.get("description") or "").strip(),
        "profile_home": str(home) if home is not None else "",
        "model": model,
        "provider": provider,
    }


# ── project / role-profile seat bindings ──────────────────────────────────────
def _simple_yaml_load(text: str) -> dict[str, Any]:
    """Minimal indentation-aware YAML mapping reader when no host YAML module is installed."""
    root: dict[str, Any] = {}
    stack: list[tuple[int, dict[str, Any]]] = [(-1, root)]
    for raw_line in str(text or "").splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#") or stripped.startswith("- "):
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        line = stripped
        if ":" not in line:
            continue
        key, _, raw_val = line.partition(":")
        key = key.strip().strip("'\"")
        if not key:
            continue
        val = raw_val.strip()
        # Drop a trailing inline comment on unquoted scalars.
        if val and val[0] not in ("'", '"') and " #" in val:
            val = val.split(" #", 1)[0].strip()
        while len(stack) > 1 and indent <= stack[-1][0]:
            stack.pop()
        parent = stack[-1][1]
        if val == "":
            child: dict[str, Any] = {}
            parent[key] = child
            stack.append((indent, child))
            continue
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        elif val.lower() in ("true", "false"):
            parent[key] = val.lower() == "true"
            continue
        elif val.lower() in ("null", "~"):
            parent[key] = None
            continue
        elif re.fullmatch(r"-?\d+", val):
            parent[key] = int(val)
            continue
        parent[key] = val
    return root


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    data: Any = {}
    try:
        if _sdk_compat is not None and _sdk_compat.yaml_available():
            data = _sdk_compat.yaml_safe_load(text) or {}
        else:
            import yaml  # type: ignore[import-untyped]

            data = yaml.safe_load(text) or {}
    except Exception:
        data = {}
    if not isinstance(data, Mapping) or not data:
        data = _simple_yaml_load(text)
    return dict(data) if isinstance(data, Mapping) else {}


_FM_RE = re.compile(r"^---\s*$")


def _frontmatter(path: Path) -> dict[str, str]:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return {}
    if not lines or not _FM_RE.match(lines[0].strip()):
        return {}
    out: dict[str, str] = {}
    for line in lines[1:]:
        if _FM_RE.match(line.strip()):
            break
        m = re.match(r"^\s*([A-Za-z0-9_-]+)\s*:\s*(.*?)\s*$", line)
        if not m:
            continue
        val = m.group(2).strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        out[m.group(1).strip().lower()] = val
    return out


def _role_file_binding(project_root: str, role: str) -> dict[str, str]:
    role_name = str(role or "").strip().lower().lstrip("@")
    if not project_root or not role_name:
        return {}
    base = Path(project_root) / ".swarm" / "roles"
    for name in (f"{role_name}.md", f"{role_name}.yaml", f"{role_name}.yml"):
        path = base / name
        if not path.is_file():
            continue
        data: Mapping[str, Any]
        if path.suffix.lower() == ".md":
            data = _frontmatter(path)
        else:
            data = _read_yaml(path)
        binding: dict[str, str] = {}
        for key in ("route", "profile_route", "driver"):
            val = str(data.get(key) or "").strip()
            if val:
                binding[key] = val
        if binding:
            return binding
    return {}


def _role_binding_from_map(entry: Any, *, default_kind: str = "route") -> dict[str, str]:
    if isinstance(entry, str) and entry.strip():
        return {default_kind: entry.strip()}
    if isinstance(entry, Mapping):
        out: dict[str, str] = {}
        for key in ("route", "profile_route", "driver"):
            val = str(entry.get(key) or "").strip()
            if val:
                out[key] = val
        return out
    return {}


def _project_binding(project_root: str, role: str) -> tuple[dict[str, str], str]:
    """Return (binding, source) from ``.swarm/project.yaml`` for *role* / project default."""
    if not project_root:
        return {}, ""
    data = _read_yaml(Path(project_root) / ".swarm" / "project.yaml")
    if not data:
        return {}, ""
    role_key = str(role or "").strip().lower().lstrip("@")
    for map_key, default_kind in (
        ("role_profiles", "route"),
        ("role_routes", "route"),
        ("routes", "route"),
        ("roles", "route"),
        ("profile_routes", "profile_route"),
    ):
        mapping = data.get(map_key)
        if not isinstance(mapping, Mapping):
            continue
        for candidate in (role_key, f"@{role_key}"):
            if candidate and candidate in mapping:
                binding = _role_binding_from_map(mapping.get(candidate), default_kind=default_kind)
                if binding:
                    return binding, f"project.{map_key}.{role_key}"
    for key in ("route", "default_route"):
        val = str(data.get(key) or "").strip()
        if val:
            return {"route": val}, f"project.{key}"
    for key in ("profile_route", "default_profile_route"):
        val = str(data.get(key) or "").strip()
        if val:
            return {"profile_route": val}, f"project.{key}"
    return {}, ""


def _ctx_role_binding(ctx: Any, role: str) -> dict[str, str]:
    role_key = str(role or "").strip().lower().lstrip("@")
    if ctx is None or not role_key or not hasattr(ctx, "get_config"):
        return {}
    for cfg_key in ("swarm_role_routes", "swarm_routes"):
        try:
            mapping = ctx.get_config(cfg_key, {}) or {}
        except Exception:
            mapping = {}
        if not isinstance(mapping, Mapping):
            continue
        for candidate in (role_key, f"@{role_key}"):
            if candidate in mapping:
                binding = _role_binding_from_map(mapping.get(candidate))
                if binding:
                    return binding
    return {}


def resolve_seat_binding(
    *,
    role_profile: str = "",
    route: str = "",
    profile_route: str = "",
    driver: str = "",
    ctx: Any = None,
    project_root: str = "",
    packet: Any = None,
    member: Any = None,
    config: Any = None,
    include_secrets: bool = False,
) -> dict[str, Any]:
    """Resolve a seat's optional ``route``/``profile_route``/``driver`` binding.

    Precedence: explicit/seat-packet binding -> role profile (``swarm_role_routes`` config or
    ``.swarm/roles/<role>.{md,yaml}``) -> ``.swarm/project.yaml`` role map -> project default.
    """
    pkt = dict(packet) if isinstance(packet, Mapping) else {}
    mem = dict(member) if isinstance(member, Mapping) else {}
    role = str(role_profile or mem.get("role_profile") or pkt.get("role_profile") or "").strip().lower()
    route_name = str(route or pkt.get("route") or pkt.get("model_route") or mem.get("route") or "").strip()
    profile_name = str(
        profile_route or pkt.get("profile_route") or mem.get("profile_route") or ""
    ).strip()
    driver_name = str(driver or pkt.get("driver") or mem.get("driver") or "").strip().lower()
    source = "explicit" if (route_name or profile_name) else ""
    if not (route_name or profile_name):
        role_bind = _ctx_role_binding(ctx, role) or _role_file_binding(str(project_root or ""), role)
        if role_bind:
            route_name = str(role_bind.get("route") or "").strip()
            profile_name = str(role_bind.get("profile_route") or "").strip()
            driver_name = driver_name or str(role_bind.get("driver") or "").strip().lower()
            source = f"role_profile:{role}" if role else "role_profile"
    if not (route_name or profile_name):
        proj_bind, proj_src = _project_binding(str(project_root or ""), role)
        if proj_bind:
            route_name = str(proj_bind.get("route") or "").strip()
            profile_name = str(proj_bind.get("profile_route") or "").strip()
            driver_name = driver_name or str(proj_bind.get("driver") or "").strip().lower()
            source = proj_src
    if profile_name:
        resolved = resolve_profile_route(
            profile_name, ctx=ctx, config=config, include_secrets=include_secrets
        )
        resolved["driver"] = driver_name
        resolved["source"] = source or "explicit"
        resolved["role_profile"] = role
        return resolved
    if route_name:
        resolved = resolve_route(route_name, ctx=ctx, config=config, include_secrets=include_secrets)
        resolved["driver"] = driver_name
        resolved["source"] = source or "explicit"
        resolved["role_profile"] = role
        return resolved
    return {
        "ok": True,
        "kind": "none",
        "route": "",
        "profile_route": "",
        "driver": driver_name,
        "source": source or "none",
        "role_profile": role,
    }


# ── routing ledger ────────────────────────────────────────────────────────────
def routing_ledger_path(*, hermes_home: str | Path | None = None) -> Path | None:
    """``<HERMES_HOME>/plugin-data/advanced-delegation/routing-ledger.jsonl`` or ``None``."""
    home: Path | None = None
    if hermes_home is not None:
        home = Path(hermes_home)
    else:
        if _sdk_compat is not None:
            with contextlib.suppress(Exception):
                home = _sdk_compat.hermes_home()
        if home is None:
            raw = str(os.environ.get("HERMES_HOME") or "").strip()
            home = Path(raw) if raw else None
    if home is None:
        return None
    return Path(home) / "plugin-data" / "advanced-delegation" / "routing-ledger.jsonl"


def read_routing_ledger(
    limit: int = 50,
    *,
    path: str | Path | None = None,
    hermes_home: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Read the advanced-delegation routing ledger when present (malformed lines skipped)."""
    ledger = Path(path) if path is not None else routing_ledger_path(hermes_home=hermes_home)
    if ledger is None or not ledger.is_file():
        return []
    rows: list[dict[str, Any]] = []
    try:
        with ledger.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                text = line.strip()
                if not text:
                    continue
                try:
                    parsed = json.loads(text)
                except Exception:
                    continue
                if isinstance(parsed, Mapping):
                    rows.append(dict(redact_secrets(parsed)))
    except OSError:
        return []
    lim = int(limit or 0)
    if lim > 0 and len(rows) > lim:
        rows = rows[-lim:]
    return rows


def active_routes_snapshot(
    ctx: Any = None,
    *,
    config: Any = None,
    ledger_limit: int = 50,
    hermes_home: str | Path | None = None,
) -> dict[str, Any]:
    """Everything a read-only Cockpit/CLI view needs: routes, profiles, recent ledger."""
    snap = delegation_snapshot(ctx, config=config)
    snap["recent_ledger"] = read_routing_ledger(ledger_limit, hermes_home=hermes_home)
    return snap


def format_routes_text(ctx: Any = None, *, snapshot: Mapping[str, Any] | None = None) -> str:
    """Compact human-readable route table that points at ``hermes delegation config``."""
    snap = dict(snapshot) if isinstance(snapshot, Mapping) else active_routes_snapshot(ctx)
    lines = ["hermes-swarm delegation routes (read-only)"]
    lines.append(f"  active backend: {snap.get('active_backend') or 'default'}")
    model_map = snap.get("model_map") if isinstance(snap.get("model_map"), Mapping) else {}
    options = model_map.get("options") if isinstance(model_map.get("options"), list) else []
    if options:
        lines.append("  model routes:")
        for entry in options:
            if not isinstance(entry, Mapping):
                continue
            nm = str(entry.get("name") or "").strip()
            if not nm:
                continue
            bits = []
            if entry.get("provider"):
                bits.append(str(entry.get("provider")))
            if entry.get("model"):
                bits.append(str(entry.get("model")))
            target = f" -> {'/'.join(bits)}" if bits else ""
            desc = f" — {entry.get('description')}" if entry.get("description") else ""
            default_mark = " (default)" if nm == str(model_map.get("default") or "") else ""
            lines.append(f"    {nm}{default_mark}{target}{desc}")
    else:
        lines.append("  model routes: none configured")
    profile_routes = snap.get("profile_routes") if isinstance(snap.get("profile_routes"), Mapping) else {}
    profiles = profile_routes.get("profiles") if isinstance(profile_routes.get("profiles"), list) else []
    if profiles:
        lines.append("  profile routes:")
        for entry in profiles:
            if not isinstance(entry, Mapping):
                continue
            nm = str(entry.get("name") or entry.get("profile") or "").strip()
            if not nm:
                continue
            desc = f" — {entry.get('description')}" if entry.get("description") else ""
            default_mark = " (default)" if nm == str(profile_routes.get("default") or "") else ""
            lines.append(f"    {nm}{default_mark}{desc}")
    else:
        lines.append("  profile routes: none configured")
    ledger = snap.get("recent_ledger") if isinstance(snap.get("recent_ledger"), list) else []
    if ledger:
        lines.append(f"  routing ledger: {len(ledger)} recent entr{'y' if len(ledger) == 1 else 'ies'}")
    lines.append(f"  edit these routes in Hermes: {DELEGATION_CONFIG_COMMAND}")
    return "\n".join(lines)


# ── hive_spawn route/profile binding bridge ───────────────────────────────────
# The spawn tool predates route/profile_route arguments, so we attach a tiny pass-through
# wrapper around the plugin's own handler/spawn_step (never Hermes core).  A binding travels
# in a ContextVar for the synchronous call stack, is written into the step work packet, and
# is applied to the same spawn_step overrides (model/provider/service_tier/reasoning_effort).
_SPAWN_BINDINGS: contextvars.ContextVar[tuple[dict[str, str], ...]] = contextvars.ContextVar(
    "hermes_swarm_spawn_route_bindings", default=()
)
_BRIDGE_LOCK = threading.Lock()


def _import_plugin_module(suffix: str) -> Any:
    pkg = str(__package__ or "")
    if pkg.endswith("._host"):
        pkg = pkg[: -len("._host")]
    candidates: list[str] = []
    if pkg:
        candidates.append(f"{pkg}.{suffix}")
    candidates.extend((suffix, f"packages.plugin.{suffix}"))
    for name in candidates:
        mod = sys.modules.get(name)
        if mod is not None:
            return mod
    for name in candidates:
        try:
            return importlib.import_module(name)
        except Exception:
            continue
    for name, mod in list(sys.modules.items()):
        if name.endswith(f".{suffix}") or name == suffix:
            return mod
    return None


def extract_bind_args(args: Any) -> dict[str, str]:
    if not isinstance(args, Mapping):
        return {}
    out: dict[str, str] = {}
    for key in ("route", "profile_route", "driver"):
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            out[key] = val.strip()
    if "route" not in out and isinstance(args.get("model_route"), str) and args["model_route"].strip():
        out["route"] = args["model_route"].strip()
    return out


def _update_packet(conn: Any, scope_id: str, step_id: int, patch: dict[str, Any]) -> None:
    if conn is None or not patch:
        return
    wp = _import_plugin_module("_runner.work_packet")
    fn = getattr(wp, "_update_step_packet", None) if wp is not None else None
    if callable(fn):
        try:
            fn(conn, scope_id, int(step_id), patch)
            return
        except Exception:
            pass
    state = _import_plugin_module("_runner.state")
    write_fn = getattr(state, "_db_write", None) if state is not None else None

    def _op() -> None:
        row = conn.execute(
            "SELECT work_packet_json FROM steps WHERE scope_id=? AND step_id=?",
            (scope_id, int(step_id)),
        ).fetchone()
        if row is None:
            return
        packet = {}
        with contextlib.suppress(Exception):
            parsed = json.loads(row[0] or "{}")
            if isinstance(parsed, dict):
                packet = parsed
        packet.update(patch)
        conn.execute(
            "UPDATE steps SET work_packet_json=? WHERE scope_id=? AND step_id=?",
            (json.dumps(packet), scope_id, int(step_id)),
        )

    with contextlib.suppress(Exception):
        if callable(write_fn):
            write_fn(conn, _op)
        else:
            _op()
            with contextlib.suppress(Exception):
                conn.commit()


def wrap_hive_spawn(original: Any) -> Any:
    """Return a wrapper that records ``route``/``profile_route``/``driver`` for a spawn."""
    if not callable(original) or getattr(original, "_hsw_route_bridge", False):
        return original

    def _wrapped(args: Any = None, session_id: str = "", task_id: str = "", **kwargs: Any) -> Any:
        safe_args = args
        if isinstance(args, Mapping):
            safe_args = dict(args)
            workers_key = "workers" if safe_args.get("workers") is not None else ("team" if safe_args.get("team") is not None else "")
            workers = safe_args.get(workers_key) if workers_key else None
            shared = extract_bind_args(safe_args)
            if workers_key and isinstance(workers, (list, tuple)):
                # The batch handler builds each worker's sub-args from its own item; propagate a
                # top-level route/profile_route/driver so every seat gets the shared binding.
                if shared:
                    new_workers = []
                    changed = False
                    for item in workers:
                        if isinstance(item, Mapping):
                            it = dict(item)
                            for k, v in shared.items():
                                if not it.get(k):
                                    it[k] = v
                                    changed = True
                            new_workers.append(it)
                        else:
                            new_workers.append(item)
                    if changed:
                        safe_args[workers_key] = new_workers
                return original(safe_args, session_id=session_id, task_id=task_id, **kwargs)
            binding = extract_bind_args(safe_args)
            if binding:
                token = _SPAWN_BINDINGS.set(_SPAWN_BINDINGS.get() + (binding,))
                try:
                    return original(safe_args, session_id=session_id, task_id=task_id, **kwargs)
                finally:
                    _SPAWN_BINDINGS.reset(token)
        return original(args, session_id=session_id, task_id=task_id, **kwargs)

    _wrapped._hsw_route_bridge = True  # type: ignore[attr-defined]
    _wrapped.__name__ = getattr(original, "__name__", "hive_spawn")
    _wrapped.__doc__ = getattr(original, "__doc__", None)
    return _wrapped


def wrap_spawn_step(original: Any) -> Any:
    """Return a ``spawn_step`` wrapper applying the active seat route binding."""
    if not callable(original) or getattr(original, "_hsw_route_bridge", False):
        return original

    def _wrapped(ctx: Any, conn: Any, scope_id: str, step_id: int, **overrides: Any) -> Any:
        stack = _SPAWN_BINDINGS.get()
        if not stack:
            return original(ctx, conn, scope_id, step_id, **overrides)
        binding = stack[-1]
        try:
            row = conn.execute(
                "SELECT * FROM steps WHERE scope_id=? AND step_id=? LIMIT 1",
                (scope_id, int(step_id)),
            ).fetchone()
            step = dict(row) if row is not None else {}
            packet: dict[str, Any] = {}
            with contextlib.suppress(Exception):
                parsed = json.loads(step.get("work_packet_json") or "{}")
                if isinstance(parsed, dict):
                    packet = parsed
            patch: dict[str, Any] = {}
            for key in ("route", "profile_route", "driver"):
                if binding.get(key):
                    patch[key] = binding[key]
            resolved = resolve_seat_binding(
                role_profile=str(step.get("role_profile") or overrides.get("role_profile") or ""),
                route=str(binding.get("route") or ""),
                profile_route=str(binding.get("profile_route") or ""),
                driver=str(binding.get("driver") or ""),
                ctx=ctx,
                project_root=str(packet.get("project_root") or packet.get("cwd") or ""),
                packet=packet,
                include_secrets=True,
            )
            if resolved.get("ok"):
                if resolved.get("kind") and resolved.get("kind") != "none":
                    patch["route_kind"] = str(resolved.get("kind") or "")
                if resolved.get("model"):
                    patch["route_model"] = str(resolved.get("model") or "")
                if resolved.get("provider"):
                    patch["route_provider"] = str(resolved.get("provider") or "")
                if resolved.get("source"):
                    patch["route_source"] = str(resolved.get("source") or "")
                if str(resolved.get("kind") or "") in ("route", "profile_route"):
                    if resolved.get("model"):
                        overrides.setdefault("model", str(resolved.get("model") or ""))
                    if resolved.get("provider"):
                        overrides.setdefault("provider", str(resolved.get("provider") or ""))
                    if resolved.get("service_tier"):
                        overrides.setdefault("service_tier", str(resolved.get("service_tier") or ""))
                    if resolved.get("reasoning_effort"):
                        overrides.setdefault("reasoning_effort", str(resolved.get("reasoning_effort") or ""))
            else:
                patch["route_error"] = str(resolved.get("error") or "unknown route binding")[:240]
            _update_packet(conn, scope_id, int(step_id), patch)
        except Exception:
            pass
        return original(ctx, conn, scope_id, step_id, **overrides)

    _wrapped._hsw_route_bridge = True  # type: ignore[attr-defined]
    _wrapped.__name__ = getattr(original, "__name__", "spawn_step")
    _wrapped.__doc__ = getattr(original, "__doc__", None)
    return _wrapped


def install_spawn_bridge(
    ctx: Any = None,
    *,
    tools_module: Any = None,
    loop_driver_module: Any = None,
    collab_module: Any = None,
) -> dict[str, Any]:
    """Install the idempotent hive_spawn/spawn_step route bridge on the plugin's own modules."""
    out: dict[str, Any] = {"ok": False, "hive_spawn": False, "spawn_step": False}
    with _BRIDGE_LOCK:
        tools_mod = tools_module if tools_module is not None else _import_plugin_module("tools")
        if tools_mod is not None:
            orig = getattr(tools_mod, "hive_spawn", None)
            if callable(orig) and not getattr(orig, "_hsw_route_bridge", False):
                wrapped = wrap_hive_spawn(orig)
                try:
                    setattr(tools_mod, "hive_spawn", wrapped)
                    out["hive_spawn"] = True
                except Exception:
                    out["hive_spawn"] = False
            elif getattr(orig, "_hsw_route_bridge", False):
                out["hive_spawn"] = True
        # Update the collab handler registry too, if this process wires it separately.
        collab_mod = collab_module if collab_module is not None else _import_plugin_module("_tools.collab")
        if collab_mod is not None:
            handlers = getattr(collab_mod, "TOOL_HANDLERS", None)
            if isinstance(handlers, dict) and callable(getattr(tools_mod, "hive_spawn", None)):
                handlers["hive_spawn"] = getattr(tools_mod, "hive_spawn")
        ld_mod = loop_driver_module if loop_driver_module is not None else _import_plugin_module("loop_driver")
        if ld_mod is not None:
            orig_step = getattr(ld_mod, "spawn_step", None)
            if callable(orig_step) and not getattr(orig_step, "_hsw_route_bridge", False):
                wrapped_step = wrap_spawn_step(orig_step)
                try:
                    setattr(ld_mod, "spawn_step", wrapped_step)
                    out["spawn_step"] = True
                except Exception:
                    out["spawn_step"] = False
            elif getattr(orig_step, "_hsw_route_bridge", False):
                out["spawn_step"] = True
        out["ok"] = bool(out["hive_spawn"] or out["spawn_step"])
    return out


def reset_for_tests() -> None:
    """Drop the in-flight binding stack (wrappers stay installed and harmless)."""
    _SPAWN_BINDINGS.set(())
