"""Configuration loading, YAML override refresh, and uncapped runtime limits for hermes-swarm."""

from __future__ import annotations

import collections
import contextlib
import importlib
import inspect
import json
import os
import sys
import tempfile
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from . import logs
from .state import (
    _ACTIVATION_MODES, _CLAIMS_ENFORCE_MODES, _CONFIG_LOCK, _DEFAULT_TOPOLOGIES, _INTERACTION_MODES,
    _ISOLATION_MODES, _MASCOT_MOTIONS, _MEMBERS_DENSITIES, _MODEL_TIERS, _PROACTIVE_SUGGESTION_MODES,
    _PROFILE_CHOICES, _QA_GATE_MODES, _RUNTIME_CONFIG, _RUNTIME_CONFIG_DEFAULTS,
    _TIER3_OVERNIGHT_POLICIES, _bus_mod, _hermes_home_dir, _loop_driver, _path_utils, _policies, _rt,
    get_plugin_ctx, logger,
)

#: One stable ``sys.modules`` key for the SDK glue, shared with the runner, board and dashboard.
_SDK_MODULE_KEY = "hermes_swarm_sdk_compat"
_SDK_TARGET = Path(__file__).resolve().parent.parent / "_host" / "sdk_compat.py"


def _sdk_module() -> Any:
    """``_host/sdk_compat`` (the one module that knows the host's public YAML reader)."""
    cached = sys.modules.get(_SDK_MODULE_KEY)
    if cached is not None:
        return cached
    loader = getattr(_path_utils, "load_sibling_module", None) if _path_utils is not None else None
    if callable(loader) and _SDK_TARGET.is_file():
        try:
            return loader("", _SDK_MODULE_KEY, _SDK_TARGET)
        except Exception:
            return None
    return None


def _yaml_safe_load() -> Any:
    """The host's ``hermes_yaml.safe_load`` through the seam, or ``None`` when absent.

    Stock Hermes ships ``hermes_yaml``; PyYAML is only the older-host fallback inside
    ``sdk_compat``. This module never imports either directly. Availability is answered *before*
    the call so an absent reader is a ``missing`` dependency, not a parse error.
    """
    sdk = _sdk_module()
    if sdk is None:
        return None
    available = getattr(sdk, "yaml_available", None)
    if callable(available):
        try:
            if not available():
                return None
        except Exception:
            return None
    fn = getattr(sdk, "yaml_safe_load", None)
    return fn if callable(fn) else None


# OPS-01: a missing PyYAML is reported as a typed, actionable warning instead of a
# silent skip (or a traceback). ``dependency_status()`` exposes the same fact.
_YAML_DEP_REPORTED = False
_YAML_STATUS = "unknown"
# SILENT-01: a malformed config.yaml must be *visible* (status + line/column + telemetry),
# never a silent ``return {}`` that leaves the plugin on defaults with no explanation.
_YAML_PARSE_ERROR: dict[str, Any] | None = None

#: Bounded ring of swallowed-but-reportable internal errors (SILENT-01 telemetry). These are the
#: spots that used to ``pass``/``return {}``; the counter is surfaced by ``/state`` and the
#: support bundle so a silent failure becomes an observable one.
_INTERNAL_WARNINGS_MAX = 200
_INTERNAL_WARNING_RECENT: collections.deque[dict[str, Any]] = collections.deque(maxlen=_INTERNAL_WARNINGS_MAX)
_INTERNAL_WARNING_COUNTS: dict[str, int] = {}
_INTERNAL_WARNING_LAST: dict[str, dict[str, Any]] = {}


def record_internal_warning(area: str, code: str, detail: str = "") -> dict[str, Any]:
    """Record a non-fatal internal error (SILENT-01); never raises, never floods.

    ``area`` names the subsystem (``config``, ``fork``, ``lineage``, ``packets``, ``fts`` …),
    ``code`` the machine-readable reason, ``detail`` a short human hint. Returns the recorded
    entry so callers can hand it back in their own payload.
    """
    rec = {
        "area": str(area or "internal")[:48],
        "code": str(code or "unknown")[:64],
        "detail": str(detail or "")[:400],
        "ts": time.time(),
        "count": 0,
    }
    key = f"{rec['area']}:{rec['code']}"
    try:
        _INTERNAL_WARNING_COUNTS[key] = int(_INTERNAL_WARNING_COUNTS.get(key, 0)) + 1
        rec["count"] = _INTERNAL_WARNING_COUNTS[key]
        _INTERNAL_WARNING_LAST[key] = dict(rec)
        _INTERNAL_WARNING_RECENT.append(rec)
    except Exception:
        pass
    return rec


def internal_warnings() -> dict[str, Any]:
    """Snapshot of recorded internal warnings for ``/state`` and the support bundle."""
    counts = dict(_INTERNAL_WARNING_COUNTS)
    return {
        "count": int(sum(counts.values())),
        "by_area": dict(counts),
        "recent": [dict(x) for x in list(_INTERNAL_WARNING_RECENT)[-20:]],
        "last": {k: dict(v) for k, v in _INTERNAL_WARNING_LAST.items()},
    }


def reset_internal_warnings() -> None:
    """Test/doctor hook: clear the warning ring and the YAML parse-error state."""
    global _YAML_PARSE_ERROR
    _INTERNAL_WARNING_COUNTS.clear()
    _INTERNAL_WARNING_LAST.clear()
    _INTERNAL_WARNING_RECENT.clear()
    _YAML_PARSE_ERROR = None


def yaml_parse_error() -> dict[str, Any] | None:
    """The last ``config.yaml`` syntax error (line/column/problem), or ``None``."""
    return dict(_YAML_PARSE_ERROR) if _YAML_PARSE_ERROR else None



def _missing_yaml_payload() -> dict[str, Any]:
    return {
        "ok": False,
        "error": (
            "Neither hermes_yaml (shipped with Hermes) nor PyYAML could be read, so "
            "hermes-swarm plugin overrides in config.yaml are ignored."
        ),
        "error_code": "dependency_missing",
        "retryable": False,
        "next": "python -m pip install pyyaml",
        "hint": "Install PyYAML, then restart the gateway to load config.yaml overrides.",
    }


def _record_yaml_status(status: str) -> None:
    global _YAML_STATUS
    _YAML_STATUS = status
    try:
        setattr(_rt, "yaml_dependency", status)
    except Exception:
        pass


def _warn_missing_yaml(exc: BaseException) -> None:
    global _YAML_DEP_REPORTED
    if _YAML_DEP_REPORTED:
        return
    _YAML_DEP_REPORTED = True
    payload = _missing_yaml_payload()
    try:
        logger.warning(
            "hermes-swarm config: %s (error_code=%s; next: %s)",
            payload["error"],
            payload["error_code"],
            payload["next"],
            extra={
                **logs.correlation_fields(),
                "swarm_error_code": payload["error_code"],
            },
        )
        logger.debug("hermes-swarm config: yaml import failed with %s", type(exc).__name__)
    except Exception:
        pass


def dependency_status() -> dict[str, Any]:
    """Structured optional-dependency state for /state and the support bundle."""
    warn = internal_warnings()
    return {
        "pyyaml": _YAML_STATUS,
        # SILENT-01: a malformed config.yaml is a first-class, explainable state.
        "config_parse_error": yaml_parse_error(),
        "internal_warnings": int(warn.get("count") or 0),
        "internal_warning_keys": sorted((warn.get("by_area") or {}).keys()),
    }


def _get_activation_mode() -> str:
    with _CONFIG_LOCK:
        mode = str(_rt.activation_mode or "dynamic").strip().lower()
    return mode if mode in _ACTIVATION_MODES else "dynamic"


def get_runtime_config(*, refresh: bool = False) -> dict[str, Any]:
    """Return a copy of the active plugin runtime settings (optionally refreshing lazily)."""
    if refresh:
        _maybe_refresh_config(force=True)
    with _CONFIG_LOCK:
        return dict(_RUNTIME_CONFIG)


def _plugin_config_from_yaml_data(data: Mapping[str, Any]) -> dict[str, Any]:
    """Extract this plugin's override map from parsed ``config.yaml``.

    Supports both the legacy ``plugins.hermes-swarm.config`` / bare ``plugins.hermes-swarm``
    subtrees and the host's namespaced settings layout
    ``plugins.entries.hermes-swarm.{config,settings}``. Legacy values load first so the
    host-namespaced entry wins when both exist.
    """
    plugins = data.get("plugins")
    if not isinstance(plugins, Mapping):
        return {}
    out: dict[str, Any] = {}
    legacy = plugins.get("hermes-swarm")
    if isinstance(legacy, Mapping):
        sub = legacy.get("config")
        if isinstance(sub, Mapping):
            out.update({str(k): v for k, v in sub.items()})
        else:
            out.update({str(k): v for k, v in legacy.items() if str(k) != "enabled"})
    entries = plugins.get("entries")
    if isinstance(entries, Mapping):
        entry = entries.get("hermes-swarm")
        if isinstance(entry, Mapping):
            for source_key in ("config", "settings"):
                sub = entry.get(source_key)
                if isinstance(sub, Mapping):
                    out.update({str(k): v for k, v in sub.items()})
    return out


def _read_yaml_plugin_overrides() -> dict[str, Any]:
    """Read optional plugin overrides from HERMES_HOME/config.yaml (legacy + entries layouts)."""
    global _YAML_PARSE_ERROR
    cfg_path = _hermes_home_dir() / "config.yaml"
    try:
        if not cfg_path.is_file():
            # Nothing to parse is not a failure: report ok so /state does not show "unknown" forever.
            _record_yaml_status("ok")
            _YAML_PARSE_ERROR = None
            return {}
        raw = cfg_path.read_text(encoding="utf-8", errors="replace")
    except Exception as exc:
        _record_yaml_status("read_error")
        record_internal_warning("config", "config_read_error", f"{cfg_path}: {type(exc).__name__}")
        return {}
    reader = _yaml_safe_load()
    if reader is None:
        _record_yaml_status("missing")
        if "hermes-swarm" in raw:
            _warn_missing_yaml(ModuleNotFoundError("hermes_yaml"))
        return {}
    try:
        data = reader(raw) or {}
    except Exception as exc:
        # SILENT-01: honest parse status. A malformed config.yaml keeps safe defaults, but the
        # line/column, the reason, and an internal-warning counter are all recorded so
        # /swarm status, /state and the support bundle can explain *why* overrides are ignored.
        mark = getattr(exc, "problem_mark", None)
        line = int(getattr(mark, "line", 0) or 0) + 1
        column = int(getattr(mark, "column", 0) or 0) + 1
        problem = str(getattr(exc, "problem", "") or "").strip() or type(exc).__name__
        _record_yaml_status("parse_error")
        _YAML_PARSE_ERROR = {
            "path": str(cfg_path),
            "line": line,
            "column": column,
            "problem": problem[:300],
            "error_code": "config_parse_error",
        }
        record_internal_warning("config", "yaml_parse_error", f"line {line} col {column}: {problem}")
        try:
            logger.warning(
                "hermes-swarm config: config.yaml is not valid YAML at line %s, column %s (%s); "
                "plugin overrides are ignored and defaults are in use",
                line,
                column,
                problem[:200],
                extra={**logs.correlation_fields(), "swarm_error_code": "config_parse_error"},
            )
        except Exception:
            pass
        return {}
    _record_yaml_status("ok")
    _YAML_PARSE_ERROR = None
    if not isinstance(data, Mapping):
        record_internal_warning("config", "yaml_not_mapping", f"top-level {type(data).__name__} at {cfg_path}")
        return {}
    return _plugin_config_from_yaml_data(data)


_coerce_bool = _policies.coerce_bool


#: ``profile: auto`` — size the team from the goal at launch. Mirrors
#: ``_bus.profiles.AUTO_PROFILE``; that module stays the source of truth and is
#: imported lazily below so this fallback only matters when it is unavailable.
AUTO_PROFILE = "auto"

_PROFILES_MODULE_SENTINEL = object()
_profiles_module_cache: Any = _PROFILES_MODULE_SENTINEL


def _profiles_mod() -> Any:
    """Import ``_bus.profiles`` in package or bare import mode (fail-safe; ``None`` if absent)."""
    global _profiles_module_cache
    if _profiles_module_cache is _PROFILES_MODULE_SENTINEL:
        candidates: list[str] = []
        if __package__:
            candidates.append(f"{__package__.rsplit('.', 1)[0]}._bus.profiles")
        candidates.append("_bus.profiles")
        _profiles_module_cache = None
        for dotted in candidates:
            try:
                _profiles_module_cache = importlib.import_module(dotted)
                break
            except Exception:
                continue
    return _profiles_module_cache


def _profile_config_token(raw: Any) -> str:
    """Map the raw ``profile`` setting onto the token held in ``_RUNTIME_CONFIG``.

    ``auto`` (any spelling ``_bus.profiles`` recognises as elastic sizing) is kept as the
    literal :data:`AUTO_PROFILE` so the launch can size the team from the goal; presets are
    normalised to ``P<N>``; an unknown value degrades to the default preset.
    """
    text = str(raw if raw is not None else "").strip()
    if not text:
        return "P5"
    mod = _profiles_mod()
    auto = str(getattr(mod, "AUTO_PROFILE", AUTO_PROFILE) or AUTO_PROFILE).strip().lower() or AUTO_PROFILE
    if text.lower() == auto:
        return auto
    is_auto = getattr(mod, "is_auto_profile", None)
    if callable(is_auto):
        try:
            if is_auto(text):
                return auto
        except Exception:
            pass
    candidate = text.upper()
    if not candidate.startswith("P"):
        candidate = f"P{candidate}"
    return candidate if candidate in _PROFILE_CHOICES else "P5"


def _maybe_refresh_config(*, force: bool = False) -> None:
    """Lazily refresh plugin settings on hive_scope(open) or active turn start when config.yaml changes."""
    ctx = get_plugin_ctx()
    if ctx is None:
        return
    now = time.monotonic()
    if not force:
        with _CONFIG_LOCK:
            if (now - _rt.config_last_refresh_ts) < 2.0:
                return
    cfg_path = _hermes_home_dir() / "config.yaml"
    cur_mtime: float | None = None
    try:
        if cfg_path.is_file():
            cur_mtime = cfg_path.stat().st_mtime
    except Exception:
        cur_mtime = None
    with _CONFIG_LOCK:
        mtime_changed = cur_mtime is not None and cur_mtime != _rt.config_yaml_mtime
        if not force and not mtime_changed and (now - _rt.config_last_refresh_ts) < 2.0:
            return
        _rt.config_last_refresh_ts = now
        if cur_mtime is not None:
            _rt.config_yaml_mtime = cur_mtime
    _apply_config(ctx)


def _apply_config(ctx: Any) -> None:
    # Keep the correlation filter on the host's current handlers (logging reloads drop it).
    try:
        logs.install_correlation_filter()
    except Exception:
        pass
    yaml_cfg = _read_yaml_plugin_overrides()

    runtime_overrides = _read_runtime_config_overrides()

    def _cfg_get(key: str, default: Any = None) -> Any:
        if key in runtime_overrides and runtime_overrides[key] is not None:
            return runtime_overrides[key]
        sentinel = object()
        val = sentinel
        try:
            val = ctx.get_config(key, sentinel)
        except Exception:
            val = sentinel
        if val is not sentinel and val is not None:
            return val
        if key in yaml_cfg and yaml_cfg[key] is not None:
            return yaml_cfg[key]
        return default

    children_raw = None
    depth_raw = None
    source = "fallback"
    direct_children = _cfg_get("max_concurrent_children", None)
    if direct_children is not None and not isinstance(direct_children, bool):
        children_raw = direct_children
        source = "config"
    direct_depth = _cfg_get("max_spawn_depth", None)
    if direct_depth is not None and not isinstance(direct_depth, bool):
        depth_raw = direct_depth
        source = "config"

    for key in ("delegation", "delegation.max_concurrent_children"):
        try:
            val = ctx.get_config(key, None)
        except Exception:
            val = None
        if isinstance(val, Mapping):
            if children_raw is None and val.get("max_concurrent_children") is not None:
                children_raw = val.get("max_concurrent_children")
            if depth_raw is None and val.get("max_spawn_depth") is not None:
                depth_raw = val.get("max_spawn_depth")
            if val.get("max_concurrent_children") is not None or val.get("max_spawn_depth") is not None:
                source = "config"
        elif isinstance(val, int) and not isinstance(val, bool) and val >= 0 and "max_concurrent" in key and children_raw is None:
            children_raw = val
            source = "config"

    raw_enforce = str(_cfg_get("claims_enforce", "auto") or "auto").strip().lower()
    eff_claims_enforce = raw_enforce if raw_enforce in _CLAIMS_ENFORCE_MODES else "auto"
    raw_tiers = _cfg_get("swarm_model_tiers", {})
    eff_tiers = dict(raw_tiers) if isinstance(raw_tiers, Mapping) else {}

    raw_mode = None
    for mode_key in ("activation_mode", "opt_in_mode"):
        cand = _cfg_get(mode_key, None)
        if isinstance(cand, str) and cand.strip().lower() in _ACTIVATION_MODES:
            raw_mode = cand.strip().lower()
            break
    eff_mode = raw_mode or "dynamic"

    eff_children = _path_utils.clamp_nonneg_int(children_raw, 16, allow_zero_unlimited=True, max_val=None)
    eff_tree_cap = _path_utils.clamp_nonneg_int(_cfg_get("tree_cap", 0), 0, allow_zero_unlimited=True, max_val=None)
    eff_member_cap = _path_utils.clamp_nonneg_int(_cfg_get("swarm_max_members", 0), 0, allow_zero_unlimited=True, max_val=None)
    eff_spawn_depth = _path_utils.clamp_nonneg_int(depth_raw, 0, allow_zero_unlimited=True, max_val=None)
    eff_wakes = _path_utils.clamp_nonneg_int(_cfg_get("max_wakes_per_member", 0), 0, allow_zero_unlimited=True, max_val=None)
    eff_bounces = _path_utils.clamp_nonneg_int(_cfg_get("max_pair_bounces", 6), 6, allow_zero_unlimited=True, max_val=None)
    eff_retention = _path_utils.clamp_nonneg_int(_cfg_get("retention_days", 14), 14, allow_zero_unlimited=True, max_val=None)

    raw_topo = str(_cfg_get("default_topology", "auto") or "auto").strip().lower()
    eff_topo = raw_topo if raw_topo in _DEFAULT_TOPOLOGIES else "auto"
    raw_qa = str(_cfg_get("qa_gate_mode", "strict") or "strict").strip().lower()
    eff_qa = raw_qa if raw_qa in _QA_GATE_MODES else "strict"
    eff_vis_qa = _coerce_bool(_cfg_get("require_visual_qa", True), True)
    raw_motion = str(_cfg_get("mascot_motion", "smooth") or "smooth").strip().lower()
    eff_motion = raw_motion if raw_motion in _MASCOT_MOTIONS else "smooth"
    raw_density = str(_cfg_get("default_members_density", "auto") or "auto").strip().lower()
    eff_density = raw_density if raw_density in _MEMBERS_DENSITIES else "auto"
    eff_collapse = _path_utils.clamp_nonneg_int(_cfg_get("collapse_completed_threshold", 12), 12, allow_zero_unlimited=True, max_val=None)
    eff_cost_cap = _path_utils.clamp_nonneg_float(_cfg_get("max_cost_usd_default", 0.0), 0.0, allow_zero_unlimited=True, max_val=None)
    eff_epoch_cap = _path_utils.clamp_nonneg_int(_cfg_get("default_epoch_cap", 10), 10, allow_zero_unlimited=True, max_val=None)
    eff_auto_route = _coerce_bool(_cfg_get("auto_model_routing", False), False)
    # v28 Wave 28.2B: the swarm must not register a competing DelegationProvider by default
    # (advanced-delegation owns delegation routing); the legacy model-tiers provider is opt-in.
    eff_delegation_provider_opt_in = _coerce_bool(_cfg_get("delegation_provider_opt_in", False), False)
    eff_notify = _coerce_bool(_cfg_get("notify_on_complete", True), True)
    raw_iso = str(_cfg_get("isolation_mode", "auto") or "auto").strip().lower()
    eff_iso = raw_iso if raw_iso in _ISOLATION_MODES else "auto"
    raw_t3 = str(_cfg_get("tier3_overnight_policy", "queue") or "queue").strip().lower()
    eff_t3 = raw_t3 if raw_t3 in _TIER3_OVERNIGHT_POLICIES else "queue"
    raw_iv = str(_cfg_get("interaction_mode", "pyramid") or "pyramid").strip().lower()
    eff_iv = raw_iv if raw_iv in _INTERACTION_MODES else "pyramid"
    raw_ps = str(_cfg_get("proactive_suggestions", "off") or "off").strip().lower()
    eff_ps = raw_ps if raw_ps in _PROACTIVE_SUGGESTION_MODES else "off"
    eff_scope_tok = _path_utils.clamp_nonneg_int(_cfg_get("max_scope_tokens_default", 0), 0, allow_zero_unlimited=True, max_val=None)
    eff_scope_uncached = _path_utils.clamp_nonneg_int(_cfg_get("scope_max_uncached_tokens_default", 0), 0, allow_zero_unlimited=True, max_val=None)
    eff_child_resp_tok = _path_utils.clamp_nonneg_int(_cfg_get("child_response_max_tokens", 8192), 8192, allow_zero_unlimited=True, max_val=None)
    eff_launch_tps = _path_utils.clamp_nonneg_int(_cfg_get("launch_tokens_per_seat", 0), 0, allow_zero_unlimited=True, max_val=None)
    eff_launch_min = _path_utils.clamp_nonneg_int(_cfg_get("launch_min_token_envelope", 0), 0, allow_zero_unlimited=True, max_val=None)
    eff_launch_seat_ceil = _path_utils.clamp_nonneg_int(_cfg_get("launch_seat_ceiling", 0), 0, allow_zero_unlimited=True, max_val=None)
    raw_freeze_act = str(_cfg_get("budget_freeze_action", "pause_workers") or "pause_workers").strip().lower()
    eff_freeze_act = raw_freeze_act if raw_freeze_act in ("warn", "pause_workers", "pause_all") else "pause_workers"
    eff_confirm_usd = _path_utils.clamp_nonneg_float(_cfg_get("confirm_above_usd", 0.0), 0.0, allow_zero_unlimited=True, max_val=None)
    # Note: auto_model_routing and sandbox_backend remain preserved manifest keys (zero feature purges).
    eff_max_commit_bytes = _path_utils.clamp_nonneg_int(_cfg_get("max_single_file_commit_bytes", 0), 0, allow_zero_unlimited=True, max_val=None)
    eff_nb_strip_bytes = _path_utils.clamp_nonneg_int(_cfg_get("notebook_output_strip_bytes", 0), 0, allow_zero_unlimited=True, max_val=None)
    eff_preflight_ms = _path_utils.clamp_nonneg_int(_cfg_get("preflight_cap_ms", 2000), 2000, allow_zero_unlimited=True, max_val=None)
    eff_auto_oracle_cap = _path_utils.clamp_nonneg_int(_cfg_get("auto_oracle_run_cap", 12), 12, allow_zero_unlimited=True, max_val=None)
    eff_ver_green_cap = _path_utils.clamp_nonneg_int(_cfg_get("verifier_green_max_tool_calls", 0), 0, allow_zero_unlimited=True, max_val=None)
    eff_ver_red_cap = _path_utils.clamp_nonneg_int(_cfg_get("verifier_red_max_tool_calls", 0), 0, allow_zero_unlimited=True, max_val=None)
    eff_maker_soft_cap = _path_utils.clamp_nonneg_int(_cfg_get("maker_soft_tool_call_reminder", 0), 0, allow_zero_unlimited=True, max_val=None)
    eff_maker_hard_cap = _path_utils.clamp_nonneg_int(_cfg_get("maker_hard_max_tool_calls", 0), 0, allow_zero_unlimited=True, max_val=None)
    eff_max_step_turns = _path_utils.clamp_nonneg_int(_cfg_get("max_step_turns", 0), 0, allow_zero_unlimited=True, max_val=None)
    # ``auto`` is a real, advertised choice: keep the literal token instead of coercing it
    # to ``PAUTO``/``P5`` so the launch path and ``/swarm status`` see elastic sizing.
    eff_profile = _profile_config_token(_cfg_get("profile", "P5"))
    eff_oracle = _coerce_bool(_cfg_get("oracle_anti_tamper", True), True)
    eff_playbooks = _coerce_bool(_cfg_get("playbooks_opt_in", False), False)
    eff_flame = _coerce_bool(_cfg_get("enable_flamegraph_spans", True), True)
    eff_morph = _coerce_bool(_cfg_get("dynamic_topology_morph", True), True)
    raw_rec = _cfg_get("record_globs", "")
    eff_record_globs = str(raw_rec or "").strip() if not isinstance(raw_rec, (list, tuple)) else ",".join(str(x).strip() for x in raw_rec if str(x).strip())
    raw_sandbox = str(_cfg_get("sandbox_backend", "auto") or "auto").strip().lower()
    eff_sandbox = raw_sandbox if raw_sandbox in _policies.CONFIG_CHOICES.get("sandbox_backend", ()) else "auto"
    eff_repo_lock = _coerce_bool(_cfg_get("cross_profile_repo_lock", True), True)
    raw_placement = str(_cfg_get("ui_placement", "sidecar") or "sidecar").strip().lower()
    eff_ui_placement = raw_placement if raw_placement in _policies.CONFIG_CHOICES.get("ui_placement", ("sidecar", "composer", "chat")) else "sidecar"
    raw_rsi_mode = str(_cfg_get("rsi_mode", "shadow") or "shadow").strip().lower()
    eff_rsi_mode = raw_rsi_mode if raw_rsi_mode in _policies.CONFIG_CHOICES.get("rsi_mode", ("off", "shadow", "active")) else "shadow"
    try:
        eff_rsi_share = max(0.0, min(1.0, float(_cfg_get("rsi_max_budget_share", 0.03))))
    except (TypeError, ValueError):
        eff_rsi_share = 0.03

    with _CONFIG_LOCK:
        _rt.claims_enforce_override = eff_claims_enforce if eff_claims_enforce in ("off", "warn", "refuse") else None
        _MODEL_TIERS.clear()
        _MODEL_TIERS.update(eff_tiers)
        _rt.activation_mode = eff_mode
        _RUNTIME_CONFIG.update(
            {
                "activation_mode": eff_mode,
                "claims_enforce": eff_claims_enforce,
                "profile": eff_profile,
                "retention_days": eff_retention,
                "max_concurrent_children": eff_children,
                "tree_cap": eff_tree_cap,
                "swarm_max_members": eff_member_cap,
                "max_spawn_depth": eff_spawn_depth,
                "max_wakes_per_member": eff_wakes,
                "max_pair_bounces": eff_bounces,
                "default_topology": eff_topo,
                "qa_gate_mode": eff_qa,
                "require_visual_qa": eff_vis_qa,
                "mascot_motion": eff_motion,
                "default_members_density": eff_density,
                "collapse_completed_threshold": eff_collapse,
                "max_cost_usd_default": eff_cost_cap,
                "max_scope_tokens_default": eff_scope_tok,
                "scope_max_uncached_tokens_default": eff_scope_uncached,
                "child_response_max_tokens": eff_child_resp_tok,
                "launch_tokens_per_seat": eff_launch_tps,
                "launch_min_token_envelope": eff_launch_min,
                "launch_seat_ceiling": eff_launch_seat_ceil,
                "budget_freeze_action": eff_freeze_act,
                "confirm_above_usd": eff_confirm_usd,
                "max_single_file_commit_bytes": eff_max_commit_bytes,
                "notebook_output_strip_bytes": eff_nb_strip_bytes,
                "preflight_cap_ms": eff_preflight_ms,
                "auto_oracle_run_cap": eff_auto_oracle_cap,
                "verifier_green_max_tool_calls": eff_ver_green_cap,
                "verifier_red_max_tool_calls": eff_ver_red_cap,
                "maker_soft_tool_call_reminder": eff_maker_soft_cap,
                "maker_hard_max_tool_calls": eff_maker_hard_cap,
                "max_step_turns": eff_max_step_turns,
                "default_epoch_cap": eff_epoch_cap,
                "auto_model_routing": eff_auto_route,
                "delegation_provider_opt_in": eff_delegation_provider_opt_in,
                "swarm_model_tiers": dict(eff_tiers),
                "notify_on_complete": eff_notify,
                "isolation_mode": eff_iso,
                "tier3_overnight_policy": eff_t3,
                "interaction_mode": eff_iv,
                "proactive_suggestions": eff_ps,
                "oracle_anti_tamper": eff_oracle,
                "playbooks_opt_in": eff_playbooks,
                "enable_flamegraph_spans": eff_flame,
                "dynamic_topology_morph": eff_morph,
                "record_globs": eff_record_globs,
                "sandbox_backend": eff_sandbox,
                "cross_profile_repo_lock": eff_repo_lock,
                "ui_placement": eff_ui_placement,
                "rsi_mode": eff_rsi_mode,
                "rsi_max_budget_share": eff_rsi_share,
            }
        )
        _rt.config_last_refresh_ts = time.monotonic()

    bus_m = _bus_mod()
    try:
        if hasattr(bus_m, "set_limits"):
            lim_kw: dict[str, Any] = {
                "children_max": eff_children,
                "spawn_depth": eff_spawn_depth,
                "source": source,
            }
            try:
                sig = inspect.signature(bus_m.set_limits)
                if "tree_cap" in sig.parameters:
                    lim_kw["tree_cap"] = eff_tree_cap
                if "member_cap" in sig.parameters:
                    lim_kw["member_cap"] = eff_member_cap
            except Exception:
                lim_kw["tree_cap"] = eff_tree_cap
                lim_kw["member_cap"] = eff_member_cap
            bus_m.set_limits(**lim_kw)
    except Exception as exc:
        logger.debug("hermes-swarm config set_limits partial: %s", exc)
    try:
        if hasattr(bus_m, "set_member_cap"):
            bus_m.set_member_cap(eff_member_cap)
    except Exception as exc:
        logger.debug("hermes-swarm config set_member_cap partial: %s", exc)
    try:
        if hasattr(bus_m, "set_claim_enforcement"):
            if _rt.claims_enforce_override:
                bus_m.set_claim_enforcement(_rt.claims_enforce_override)
            elif eff_claims_enforce == "auto":
                try:
                    bus_m.set_claim_enforcement(None)
                except Exception:
                    pass
        if hasattr(bus_m, "set_retention_days"):
            bus_m.set_retention_days(eff_retention)
        if hasattr(_policies, "set_record_globs"):
            _policies.set_record_globs(eff_record_globs)
        ld = _loop_driver()
        if ld is not None:
            set_wake_fn = getattr(ld, "set_wake_limits", None)
            if callable(set_wake_fn):
                set_wake_fn(max_wakes_per_member=eff_wakes, max_pair_bounces=eff_bounces)
    except Exception as exc:
        logger.debug("hermes-swarm config apply partial: %s", exc)


# ── Iteration 7: Runtime Config Overrides (EL-13 plugin-data/ JSON store) ─────
_PLUGIN_YAML_PATH = Path(__file__).resolve().parent.parent / "plugin.yaml"
_PLUGIN_SCHEMA_CACHE: dict[str, Any] = {"mtime_ns": -1, "schema": {}}


def _runtime_overrides_path() -> Path:
    return _hermes_home_dir() / "plugin-data" / "hermes-swarm" / "state" / "runtime_config_overrides.json"


def _load_plugin_config_schema() -> dict[str, dict[str, Any]]:
    try:
        st = _PLUGIN_YAML_PATH.stat()
        mtime_ns = int(st.st_mtime_ns)
    except OSError:
        return {}
    with _CONFIG_LOCK:
        if _PLUGIN_SCHEMA_CACHE["mtime_ns"] == mtime_ns and _PLUGIN_SCHEMA_CACHE["schema"]:
            return dict(_PLUGIN_SCHEMA_CACHE["schema"])
    safe_load = _yaml_safe_load()
    if not callable(safe_load):
        return {}
    try:
        raw = safe_load(_PLUGIN_YAML_PATH.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return {}
    schema_raw = raw.get("config_schema") if isinstance(raw, Mapping) else {}
    schema: dict[str, dict[str, Any]] = {}
    if isinstance(schema_raw, Mapping):
        for k, v in schema_raw.items():
            if isinstance(k, str) and isinstance(v, Mapping):
                schema[k] = dict(v)
    with _CONFIG_LOCK:
        _PLUGIN_SCHEMA_CACHE["mtime_ns"] = mtime_ns
        _PLUGIN_SCHEMA_CACHE["schema"] = schema
    return dict(schema)


def _read_runtime_config_overrides() -> dict[str, Any]:
    path = _runtime_overrides_path()
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        return dict(raw) if isinstance(raw, Mapping) else {}
    except Exception:
        return {}


def _write_runtime_config_overrides(data: Mapping[str, Any]) -> Path:
    path = _runtime_overrides_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".rcfg-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(dict(data), fh, indent=2, sort_keys=True, ensure_ascii=False)
            fh.write("\n")
            fh.flush()
            with contextlib.suppress(OSError):
                os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except Exception:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise
    return path


def _coerce_schema_value(key: str, spec: Mapping[str, Any], value: Any) -> tuple[bool, Any, str]:
    typ = str(spec.get("type") or "").strip().lower()
    choices = spec.get("choices")
    coerced: Any = value
    if typ == "boolean":
        if isinstance(value, bool):
            coerced = value
        elif isinstance(value, str) and value.strip().lower() in ("true", "1", "yes", "on"):
            coerced = True
        elif isinstance(value, str) and value.strip().lower() in ("false", "0", "no", "off"):
            coerced = False
        else:
            return False, None, f"{key} expects a boolean"
    elif typ == "integer":
        if isinstance(value, bool):
            return False, None, f"{key} expects an integer"
        try:
            coerced = int(value)
        except (TypeError, ValueError):
            return False, None, f"{key} expects an integer"
    elif typ == "number":
        if isinstance(value, bool):
            return False, None, f"{key} expects a number"
        try:
            coerced = float(value)
        except (TypeError, ValueError):
            return False, None, f"{key} expects a number"
    elif typ == "string":
        coerced = str(value if value is not None else "").strip()
    elif typ == "object":
        if not isinstance(value, Mapping):
            return False, None, f"{key} expects an object/dict"
        coerced = dict(value)
    if typ in ("integer", "number"):
        if "min" in spec and spec.get("min") is not None and coerced < spec["min"]:
            return False, None, f"{key} must be >= {spec['min']}"
        if "max" in spec and spec.get("max") is not None and coerced > spec["max"]:
            return False, None, f"{key} must be <= {spec['max']}"
    if isinstance(choices, (list, tuple)) and choices:
        norm_choices = {str(c) for c in choices}
        if str(coerced) not in norm_choices:
            return False, None, f"{key} must be one of {sorted(norm_choices)}"
    return True, coerced, ""


def _reapply_current_config() -> None:
    ctx = get_plugin_ctx()
    if ctx is not None:
        _apply_config(ctx)
        return

    class _NullCtx:
        @staticmethod
        def get_config(_key: str, default: Any = None) -> Any:
            return default

    _apply_config(_NullCtx())


def get_commit_hygiene_limits() -> dict[str, int]:
    """Return live ``max_single_file_commit_bytes`` and ``notebook_output_strip_bytes`` (``0 = unlimited``).

    Used by ``_runner/worktrees_git.py`` so operator overrides and env vars take effect live.
    """
    snap = get_runtime_config_snapshot().get("values") or {}
    raw_max_file = os.environ.get("HERMES_SWARM_MAX_SINGLE_FILE_COMMIT_BYTES")
    raw_nb_strip = os.environ.get("HERMES_SWARM_NOTEBOOK_OUTPUT_STRIP_BYTES")
    max_file = _path_utils.clamp_nonneg_int(
        raw_max_file if raw_max_file not in (None, "") else snap.get("max_single_file_commit_bytes", 0),
        0,
        allow_zero_unlimited=True,
        max_val=None,
    )
    nb_strip = _path_utils.clamp_nonneg_int(
        raw_nb_strip if raw_nb_strip not in (None, "") else snap.get("notebook_output_strip_bytes", 0),
        0,
        allow_zero_unlimited=True,
        max_val=None,
    )
    return {
        "max_single_file_commit_bytes": int(max_file),
        "notebook_output_strip_bytes": int(nb_strip),
    }


def get_runtime_config_snapshot() -> dict[str, Any]:
    """Return ``{values, sources, schema, override_path}`` for Primary/HTTP/CLI config controls."""
    schema = _load_plugin_config_schema()
    overrides = _read_runtime_config_overrides()
    yaml_cfg = _read_yaml_plugin_overrides()
    ctx = get_plugin_ctx()
    with _CONFIG_LOCK:
        values = dict(_RUNTIME_CONFIG)
    sources: dict[str, str] = {}
    for k in sorted(set(schema) | set(values)):
        if k in overrides and overrides[k] is not None:
            sources[k] = "override"
        else:
            ctx_val = None
            if ctx is not None:
                with contextlib.suppress(Exception):
                    ctx_val = ctx.get_config(k, None)
            if ctx_val is not None:
                sources[k] = "config"
            elif k in yaml_cfg and yaml_cfg[k] is not None:
                sources[k] = "yaml"
            else:
                sources[k] = "default"
        if k not in values and k in schema:
            values[k] = schema[k].get("default")
    return {
        "ok": True,
        "values": values,
        "sources": sources,
        "schema": schema,
        "override_path": str(_runtime_overrides_path()),
    }


def set_runtime_config_override(key: str, value: Any) -> dict[str, Any]:
    """Validate against ``plugin.yaml``, atomically persist under ``plugin-data/``, and apply live."""
    k = str(key or "").strip()
    schema = _load_plugin_config_schema()
    if not k or k not in schema:
        return {
            "ok": False,
            "error": f"unknown config key {k!r}",
            "allowed_keys": sorted(schema.keys()),
        }
    ok, coerced, err = _coerce_schema_value(k, schema[k], value)
    if not ok:
        return {"ok": False, "error": err, "key": k}
    overrides = _read_runtime_config_overrides()
    overrides[k] = coerced
    path = _write_runtime_config_overrides(overrides)
    _reapply_current_config()
    return {
        "ok": True,
        "key": k,
        "value": coerced,
        "source": "override",
        "override_path": str(path),
        "values": dict(_RUNTIME_CONFIG),
    }


def reset_runtime_config_override(key: str | None = None) -> dict[str, Any]:
    """Remove one (or all) runtime config overrides and re-apply defaults live."""
    overrides = _read_runtime_config_overrides()
    if key is None or str(key).strip() == "":
        overrides = {}
    else:
        overrides.pop(str(key).strip(), None)
    path = _write_runtime_config_overrides(overrides)
    _reapply_current_config()
    return {
        "ok": True,
        "reset": str(key).strip() if key else "all",
        "override_path": str(path),
        "values": dict(_RUNTIME_CONFIG),
    }
