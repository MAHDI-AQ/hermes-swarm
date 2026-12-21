"""Plugin config choices/defaults, record-glob state, and string coercion.

Split out of the former monolithic ``policies.py``; the thin module facade
re-exports these names unchanged.
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any


DEFAULT_MAX_ATTEMPTS = 2


CONFIG_CHOICES: dict[str, tuple[str, ...]] = {
    "default_topology": (
        "auto",
        "hub_spoke",
        "workstream_pods",
        "pipeline",
        "adversarial",
        "research_council",
        "minimal",
        "managed",
        "triad",
    ),
    "qa_gate_mode": ("strict", "adaptive", "advisory"),
    "mascot_motion": ("smooth", "minimal", "reduced", "full", "off"),
    "default_members_density": ("auto", "cards", "matrix", "compact", "expanded"),
    "isolation_mode": ("auto", "worktree", "shared_claims"),
    "tier3_overnight_policy": ("queue", "block"),
    "activation_mode": ("dynamic", "explicit", "slash_only", "off"),
    "claims_enforce": ("auto", "off", "warn", "refuse"),
    "sandbox_backend": ("auto", "local", "docker", "ssh", "modal", "daytona", "vercel"),
    # Profile presets (P3…P128) plus `auto` (size the team from the goal at launch):
    # the presets mirror ``_bus.profiles.PROFILE_NAMES`` and `auto` is
    # ``_bus.profiles.AUTO_PROFILE``; tests/test_v25_profiles.py enforces the lockstep.
    "profile": ("auto", "P3", "P5", "P7", "P9", "P12", "P16", "P24", "P32", "P48", "P64", "P128"),
    # Wave 28.6: human interaction mode and Primary concierge suggestion policy.
    "interaction_mode": ("pyramid", "room"),
    "ui_placement": ("sidecar", "composer", "chat"),
    "rsi_mode": ("off", "shadow", "active"),
    "proactive_suggestions": ("smart", "frequent", "off"),
    "budget_freeze_action": ("warn", "pause_workers", "pause_all"),
}

CONFIG_DEFAULTS: dict[str, Any] = {
    "max_concurrent_children": 16,
    "tree_cap": 0,
    "swarm_max_members": 0,
    "max_spawn_depth": 0,
    "max_wakes_per_member": 0,
    "max_pair_bounces": 6,
    "default_topology": "auto",
    "qa_gate_mode": "strict",
    "require_visual_qa": True,
    "mascot_motion": "smooth",
    "default_members_density": "auto",
    "collapse_completed_threshold": 12,
    "max_cost_usd_default": 0.0,
    "max_scope_tokens_default": 0,
    "scope_max_uncached_tokens_default": 0,
    "child_response_max_tokens": 8192,
    "launch_tokens_per_seat": 0,
    "launch_min_token_envelope": 0,
    "launch_seat_ceiling": 0,
    "budget_freeze_action": "pause_workers",
    "confirm_above_usd": 0.0,
    "max_single_file_commit_bytes": 0,
    "notebook_output_strip_bytes": 0,
    "preflight_cap_ms": 2000,
    "auto_oracle_run_cap": 12,
    "verifier_green_max_tool_calls": 0,
    "verifier_red_max_tool_calls": 0,
    "maker_soft_tool_call_reminder": 0,
    "maker_hard_max_tool_calls": 0,
    "max_step_turns": 0,
    "default_epoch_cap": 10,
    # Preserved manifest keys (zero feature purges): auto_model_routing, sandbox_backend.
    "auto_model_routing": False,
    "delegation_provider_opt_in": False,
    "notify_on_complete": True,
    "isolation_mode": "auto",
    "tier3_overnight_policy": "queue",
    "oracle_anti_tamper": True,
    "playbooks_opt_in": False,
    "enable_flamegraph_spans": True,
    "dynamic_topology_morph": True,
    "record_globs": "",
    "sandbox_backend": "auto",
    "cross_profile_repo_lock": True,
    "activation_mode": "dynamic",
    "claims_enforce": "auto",
    "profile": "P5",
    "retention_days": 14,
    "swarm_model_tiers": {},
    "interaction_mode": "pyramid",
    "proactive_suggestions": "off",
    "ui_placement": "sidecar",
    "rsi_mode": "shadow",
    "rsi_max_budget_share": 0.03,
    "auto_janitor_on_close": False,
}

# The Desktop cockpit's `ui_prefs` slice: derived from the config policy above so
# a new choice or a changed default has exactly one owner (plugin.yaml mirrors it
# and tests/test_v25_arch_fixes.py enforces lockstep).
UI_PREF_KEYS: tuple[str, ...] = (
    "mascot_motion",
    "default_members_density",
    "collapse_completed_threshold",
    "default_topology",
    "qa_gate_mode",
    "notify_on_complete",
)
UI_PREF_ENUM_KEYS: tuple[str, ...] = (
    "mascot_motion",
    "default_members_density",
    "default_topology",
    "qa_gate_mode",
)
COLLAPSE_THRESHOLD_CAP = 128


def ui_pref_defaults() -> dict[str, Any]:
    """Return the default ``ui_prefs`` payload, derived from ``CONFIG_DEFAULTS``."""
    return {key: CONFIG_DEFAULTS[key] for key in UI_PREF_KEYS}


MANIFEST_VERSION_FALLBACK = "0.0.0-unknown"
# One parser for plugin.yaml: the manifest's top-level ``version:`` scalar.
MANIFEST_VERSION_RE = re.compile(
    r"^\s*version\s*:\s*['\"]?([0-9]+\.[0-9]+\.[0-9]+(?:[-+][A-Za-z0-9._-]+)?)['\"]?\s*(?:#.*)?$",
    re.MULTILINE,
)


def parse_manifest_version(text: str, fallback: str = MANIFEST_VERSION_FALLBACK) -> str:
    """Extract the top-level semver from manifest text (or ``fallback``)."""
    match = MANIFEST_VERSION_RE.search(text or "")
    if match and match.group(1).strip():
        return match.group(1).strip()
    return fallback


def read_manifest_version(manifest_path: Any, fallback: str = MANIFEST_VERSION_FALLBACK) -> str:
    """Read the plugin version from a manifest path without a YAML dependency."""
    try:
        text = Path(manifest_path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return fallback
    return parse_manifest_version(text, fallback)


def _coerce_str_tuple(raw: Any) -> tuple[str, ...]:
    if raw is None:
        return ()
    if isinstance(raw, str):
        txt = raw.strip()
        if not txt:
            return ()
        if txt.startswith("["):
            try:
                parsed = json.loads(txt)
                if isinstance(parsed, list):
                    return tuple(str(x).strip() for x in parsed if str(x).strip())
            except Exception:
                pass
        return tuple(p.strip() for p in txt.split(",") if p.strip())
    if isinstance(raw, (list, tuple, set, frozenset)):
        return tuple(str(x).strip() for x in raw if str(x).strip())
    return ()


_DEFAULT_RECORD_GLOBS: tuple[str, ...] = (".swarm/**",)

_RECORD_GLOBS_OVERRIDE: tuple[str, ...] | None = None


def set_record_globs(globs: Any) -> None:
    """Replace the record-write globs from plugin config (empty/None restores the defaults)."""
    global _RECORD_GLOBS_OVERRIDE
    items = _coerce_str_tuple(globs)
    _RECORD_GLOBS_OVERRIDE = items or None


def record_globs() -> tuple[str, ...]:
    """Active record-write globs (config override or the shipped minimal defaults)."""
    return _RECORD_GLOBS_OVERRIDE or _DEFAULT_RECORD_GLOBS


# ---------------------------------------------------------------------------
# runtime config readers (SILENT-03: a parsed key must have a real reader)
# ---------------------------------------------------------------------------
def coerce_bool(raw: Any, default: bool = False) -> bool:
    """Canonical boolean coercion shared across policy, hooks, and tools (AC-04)."""
    if isinstance(raw, bool):
        return raw
    if raw is None:
        return bool(default)
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return bool(raw)
    text = str(raw).strip().lower()
    if text in ("1", "true", "yes", "on", "y"):
        return True
    if text in ("0", "false", "no", "off", "n"):
        return False
    return bool(default)


_coerce_bool = coerce_bool


def runtime_config_doc() -> dict[str, Any]:
    """The live plugin config slice (``_hooks.state._RUNTIME_CONFIG``) or ``{}``.

    Read out of ``sys.modules`` on purpose: ``_oracles``/policy readers sit below
    ``_hooks`` in the import graph, and importing the hooks package from here would
    invert the layering (and cost a cold-chat import). Absent state means the shipped
    defaults, which is what a non-swarm session should see anyway.
    """
    import sys as _sys

    fallback: dict[str, Any] | None = None
    for name, mod in list(_sys.modules.items()):
        if not (name == "state" or name.endswith(".state")):
            continue
        cfg = getattr(mod, "_RUNTIME_CONFIG", None)
        if isinstance(cfg, dict):
            if name.endswith("._hooks.state") or name == "_hooks.state":
                return dict(cfg)
            fallback = fallback or dict(cfg)
    return fallback or {}


def config_value(key: str, default: Any = None) -> Any:
    """One live plugin setting, falling back to ``CONFIG_DEFAULTS`` and then ``default``."""
    doc = runtime_config_doc()
    if key in doc and doc[key] is not None:
        return doc[key]
    if key in CONFIG_DEFAULTS:
        return CONFIG_DEFAULTS[key]
    return default


def require_visual_qa(default: bool | None = None) -> bool:
    """Whether a web/HTML step must pass the visual QA oracle (``require_visual_qa``).

    The config key is consumed by ``_oracles/builtins.py`` (via ``_oracles.visual``):
    when it is true, an HTML/UI step's built-in oracle renders the page headlessly
    and fails on uncaught console/page errors; when false, no visual check runs.
    """
    fallback = bool(CONFIG_DEFAULTS["require_visual_qa"] if default is None else default)
    doc = runtime_config_doc()
    raw = doc.get("require_visual_qa") if isinstance(doc, dict) else None
    return _coerce_bool(raw, fallback) if raw is not None else fallback


# ---------------------------------------------------------------------------
# Wave 28.6 — human interaction modes (pyramid default | room opt-in) and
# Primary concierge proactive-suggestion policy.
# ---------------------------------------------------------------------------
INTERACTION_MODES: tuple[str, ...] = ("pyramid", "room")
PROACTIVE_SUGGESTION_MODES: tuple[str, ...] = ("smart", "frequent", "off")
INTERACTION_PYRAMID = "pyramid"
INTERACTION_ROOM = "room"


def _strict_interaction_mode(raw: Any) -> str:
    """Normalize a known interaction-mode spelling; ``""`` for anything else."""
    text = str(raw or "").strip().lower().replace("-", "_")
    if not text:
        return ""
    if text in ("pyramid", "default", "chain", "chain_of_command", "hierarchy"):
        return "pyramid"
    if text in ("room", "group", "group_room", "open_room"):
        return "room"
    return ""


def normalize_interaction_mode(raw: Any, default: str = "pyramid") -> str:
    """Return a valid interaction mode; unknown values safely fall back to pyramid."""
    normalized = _strict_interaction_mode(raw)
    if normalized:
        return normalized
    return default if default in INTERACTION_MODES else "pyramid"


def _strict_proactive_suggestions(raw: Any) -> str:
    if isinstance(raw, bool):
        # Unquoted YAML ``off`` parses as boolean False (YAML 1.1); treat it as the choice.
        return "off" if raw is False else "smart"
    text = str(raw or "").strip().lower().replace("-", "_")
    if not text:
        return ""
    if text in ("smart", "default", "auto", "balanced"):
        return "smart"
    if text in ("frequent", "always", "high", "chatty"):
        return "frequent"
    if text in ("off", "none", "never", "quiet", "silent"):
        return "off"
    return ""


def normalize_proactive_suggestions(raw: Any, default: str = "off") -> str:
    normalized = _strict_proactive_suggestions(raw)
    if normalized:
        return normalized
    return default if default in PROACTIVE_SUGGESTION_MODES else "off"


def interaction_overrides(raw_args: Any) -> dict[str, str]:
    """Extract per-run ``interaction_mode`` / ``proactive_suggestions`` flag overrides.

    Accepts explicit keys (also nested under ``config``), boolean ``room`` / ``pyramid``
    flags, and a ``flags`` / ``run_flags`` string or list (``--room``, ``--pyramid``,
    ``--interaction-mode=room``, ``--suggestions=off``).  Unknown values are ignored so
    the cascade can supply the next valid layer.
    """
    out: dict[str, str] = {}
    if not isinstance(raw_args, Mapping):
        return out

    containers: list[Mapping[str, Any]] = [raw_args]
    nested = raw_args.get("config")
    if isinstance(nested, Mapping):
        containers.append(nested)

    for container in containers:
        if "interaction_mode" not in out and container.get("interaction_mode") is not None:
            mode = _strict_interaction_mode(container.get("interaction_mode"))
            if mode:
                out["interaction_mode"] = mode
        if "proactive_suggestions" not in out and container.get("proactive_suggestions") is not None:
            ps = _strict_proactive_suggestions(container.get("proactive_suggestions"))
            if ps:
                out["proactive_suggestions"] = ps

    if "interaction_mode" not in out:
        if raw_args.get("room") is not None and _coerce_bool(raw_args.get("room"), False):
            out["interaction_mode"] = "room"
        elif raw_args.get("pyramid") is not None and _coerce_bool(raw_args.get("pyramid"), False):
            out["interaction_mode"] = "pyramid"

    raw_flags = raw_args.get("flags")
    if raw_flags is None:
        raw_flags = raw_args.get("run_flags")
    if raw_flags is None:
        raw_flags = raw_args.get("flag")
    flag_tokens: list[str] = []
    if isinstance(raw_flags, str):
        flag_tokens = [tok for tok in re.split(r"[\s,]+", raw_flags.strip()) if tok]
    elif isinstance(raw_flags, (list, tuple, set, frozenset)):
        for item in raw_flags:
            flag_tokens.extend(tok for tok in re.split(r"[\s,]+", str(item).strip()) if tok)
    for tok in flag_tokens:
        low = tok.strip().lower()
        if low in ("--room", "room"):
            out["interaction_mode"] = "room"
        elif low in ("--pyramid", "pyramid"):
            out["interaction_mode"] = "pyramid"
        elif low.startswith("--interaction-mode=") or low.startswith("--interaction_mode="):
            mode = _strict_interaction_mode(low.split("=", 1)[1])
            if mode:
                out["interaction_mode"] = mode
        elif low.startswith("--suggestions=") or low.startswith("--proactive-suggestions=") or low.startswith("--proactive="):
            ps = _strict_proactive_suggestions(low.split("=", 1)[1])
            if ps:
                out["proactive_suggestions"] = ps
    return out


_CASCADE_SENTINEL = object()
_CASCADE_MODULE: Any = _CASCADE_SENTINEL


def _cascade_module() -> Any:
    """Lazy ``_spaces.cascade`` reader (package, test-kit and flat import safe)."""
    global _CASCADE_MODULE
    if _CASCADE_MODULE is not _CASCADE_SENTINEL:
        return _CASCADE_MODULE
    _CASCADE_MODULE = None
    import importlib

    parent = (__package__ or "").rpartition(".")[0]
    if parent:
        try:
            _CASCADE_MODULE = importlib.import_module("._spaces.cascade", package=parent)
            return _CASCADE_MODULE
        except Exception:
            pass
    root = str(Path(__file__).resolve().parent.parent)
    if root not in sys.path:
        sys.path.insert(0, root)
    try:
        _CASCADE_MODULE = importlib.import_module("_spaces.cascade")
    except Exception:
        _CASCADE_MODULE = None
    return _CASCADE_MODULE


def _cascade_layers(project_root: Any) -> list[Mapping[str, Any]]:
    """Config layers from highest to lowest precedence (local -> project -> global)."""
    root = str(project_root or "").strip()
    if not root:
        return []
    mod = _cascade_module()
    resolved = None
    if mod is not None and callable(getattr(mod, "resolve_cascade", None)):
        try:
            resolved = mod.resolve_cascade(project_root=root)
        except Exception:
            resolved = None
    if not isinstance(resolved, Mapping):
        return []
    layers = resolved.get("layers")
    if not isinstance(layers, Mapping):
        return []
    out: list[Mapping[str, Any]] = []
    for name in ("local", "project", "global"):
        layer = layers.get(name)
        if isinstance(layer, Mapping) and layer:
            out.append(layer)
    return out


_PLUGIN_CFG_CACHE: dict[str, Any] = {"key": None, "data": {}}
_PLUGIN_CFG_LOCK = threading.Lock()
_SDK_COMPAT_SENTINEL = object()
_SDK_COMPAT_MODULE: Any = _SDK_COMPAT_SENTINEL


def _sdk_compat_module() -> Any:
    global _SDK_COMPAT_MODULE
    if _SDK_COMPAT_MODULE is not _SDK_COMPAT_SENTINEL:
        return _SDK_COMPAT_MODULE
    _SDK_COMPAT_MODULE = None
    import importlib

    parent = (__package__ or "").rpartition(".")[0]
    if parent:
        try:
            _SDK_COMPAT_MODULE = importlib.import_module("._host.sdk_compat", package=parent)
            return _SDK_COMPAT_MODULE
        except Exception:
            pass
    root = str(Path(__file__).resolve().parent.parent)
    if root not in sys.path:
        sys.path.insert(0, root)
    try:
        _SDK_COMPAT_MODULE = importlib.import_module("_host.sdk_compat")
    except Exception:
        _SDK_COMPAT_MODULE = None
    return _SDK_COMPAT_MODULE


def _hermes_home_path() -> Path:
    raw = str(os.environ.get("HERMES_HOME") or "").strip()
    if raw:
        return Path(raw).expanduser()
    sdk = _sdk_compat_module()
    fn = getattr(sdk, "hermes_home", None) if sdk is not None else None
    if callable(fn):
        try:
            home = fn()
            if home:
                return Path(home).expanduser()
        except Exception:
            pass
    return Path.home() / ".hermes"


def _plugin_config_section() -> dict[str, Any]:
    """Live plugin config overrides for these two keys (state doc + config.yaml)."""
    doc = runtime_config_doc()
    doc_map = dict(doc) if isinstance(doc, Mapping) else {}
    path = _hermes_home_path() / "config.yaml"
    key: tuple[str, int, int] | None = None
    try:
        st = path.stat()
        key = (str(path), int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        key = None
    file_section: dict[str, Any] = {}
    if key is not None:
        with _PLUGIN_CFG_LOCK:
            if _PLUGIN_CFG_CACHE.get("key") == key:
                file_section = dict(_PLUGIN_CFG_CACHE.get("data") or {})
            else:
                cached_data: dict[str, Any] = {}
                try:
                    text = path.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    text = ""
                parsed: Any = None
                sdk = _sdk_compat_module()
                yaml_available = getattr(sdk, "yaml_available", None) if sdk is not None else None
                yaml_load = getattr(sdk, "yaml_safe_load", None) if sdk is not None else None
                if callable(yaml_load) and (not callable(yaml_available) or yaml_available()):
                    try:
                        parsed = yaml_load(text)
                    except Exception:
                        parsed = None
                if isinstance(parsed, Mapping):
                    plugins = parsed.get("plugins")
                    if isinstance(plugins, Mapping):
                        entry = plugins.get("hermes-swarm")
                        if isinstance(entry, Mapping):
                            sub = entry.get("config")
                            if isinstance(sub, Mapping):
                                cached_data = dict(sub)
                            else:
                                cached_data = {k: v for k, v in entry.items() if k != "enabled"}
                if not cached_data:
                    for text_key in ("interaction_mode", "proactive_suggestions"):
                        m = re.search(
                            rf"^\s*{re.escape(text_key)}\s*:\s*['\"]?([A-Za-z0-9_-]+)",
                            text,
                            re.MULTILINE,
                        )
                        if m:
                            cached_data[text_key] = m.group(1)
                _PLUGIN_CFG_CACHE["key"] = key
                _PLUGIN_CFG_CACHE["data"] = dict(cached_data)
                file_section = dict(cached_data)
    merged = dict(file_section)
    for k in ("interaction_mode", "proactive_suggestions"):
        dv = doc_map.get(k)
        if dv is None:
            continue
        # ``_RUNTIME_CONFIG`` always carries the shipped default, so a default value in the
        # live state doc must not shadow an explicit value parsed from config.yaml.
        if k in merged and dv == CONFIG_DEFAULTS.get(k):
            continue
        merged[k] = dv
    return merged


def _resolve_config_choice(
    project_root: Any,
    run_override: Any,
    key: str,
    strict_fn: Any,
    default: str,
) -> str:
    overrides = interaction_overrides(run_override) if run_override else {}
    if overrides.get(key):
        picked = strict_fn(overrides.get(key))
        if picked:
            return picked
    for layer in _cascade_layers(project_root):
        if layer.get(key) is not None:
            picked = strict_fn(layer.get(key))
            if picked:
                return picked
    cfg = _plugin_config_section()
    if cfg.get(key) is not None:
        picked = strict_fn(cfg.get(key))
        if picked:
            return picked
    return default


def resolve_interaction_mode(
    project_root: Any = None,
    *,
    run_override: Any = None,
    session_id: str = "",
) -> str:
    """Resolve the effective human interaction mode: per-run > .swarm cascade > plugin config > pyramid."""
    del session_id  # kept for call-site symmetry; mode is project/config scoped
    return _resolve_config_choice(
        project_root,
        run_override,
        "interaction_mode",
        _strict_interaction_mode,
        INTERACTION_PYRAMID,
    )


def resolve_proactive_suggestions(
    project_root: Any = None,
    *,
    run_override: Any = None,
    session_id: str = "",
) -> str:
    """Resolve the Primary concierge policy: per-run > .swarm cascade > plugin config > off."""
    del session_id
    return _resolve_config_choice(
        project_root,
        run_override,
        "proactive_suggestions",
        _strict_proactive_suggestions,
        "off",
    )


def resolve_interaction_settings(
    project_root: Any = None,
    *,
    run_override: Any = None,
    scope_loop_spec: Any = None,
) -> dict[str, Any]:
    """Resolved interaction mode + concierge policy for a scope/run."""
    merged: dict[str, Any] = {}
    if isinstance(scope_loop_spec, Mapping):
        for key in ("interaction_mode", "proactive_suggestions"):
            if scope_loop_spec.get(key) is not None:
                merged[key] = scope_loop_spec.get(key)
    if isinstance(run_override, Mapping):
        overrides = interaction_overrides(run_override)
        merged.update(overrides)
    mode = resolve_interaction_mode(project_root, run_override=merged)
    ps = resolve_proactive_suggestions(project_root, run_override=merged)
    return {
        "interaction_mode": mode,
        "interaction_mode_contract": interaction_mode_contract(mode),
        "proactive_suggestions": ps,
        "proactive_suggestions_contract": proactive_suggestions_contract(ps),
    }


def interaction_mode_contract(mode: Any = "pyramid") -> dict[str, Any]:
    """Machine-readable boundary for the selected human interaction mode."""
    normalized = normalize_interaction_mode(mode)
    if normalized == "pyramid":
        return {
            "mode": "pyramid",
            "label": "Pyramid (default)",
            "human_chain": ["user", "primary", "coordinator"],
            "human_contact_chain": "User <-> Primary <-> @coordinator",
            "subagents_may_message_human": False,
            "direct_human_to_worker": False,
            "group_room_enabled": False,
            "human_direct_say": False,
            "needs_you_policy": "genuine ambiguity or Tier-3 approval only",
            "escalation_path": ["worker", "lead", "coordinator", "primary", "human"],
            "course_correction": "Primary updates NORTH_STAR.md and issues one executive steer to @coordinator",
            "board_direct_chat": "tucked_away",
        }
    return {
        "mode": "room",
        "label": "Room (opt-in)",
        "human_chain": ["user", "primary", "coordinator", "leads", "workers"],
        "human_contact_chain": "User <-> any agent / group room",
        "subagents_may_message_human": True,
        "direct_human_to_worker": True,
        "group_room_enabled": True,
        "human_direct_say": True,
        "needs_you_policy": "direct human/agent interaction; decisions still escalate",
        "escalation_path": ["worker", "lead", "coordinator", "primary", "human"],
        "course_correction": "Human may directly message any agent or group via /swarm say @<agent|all> <msg> or quote-reply",
        "board_direct_chat": "exposed",
    }


def proactive_suggestions_contract(mode: Any = "off") -> dict[str, Any]:
    """Machine-readable pitch policy for Primary's 2-3 option pitches."""
    normalized = normalize_proactive_suggestions(mode)
    if normalized == "off":
        return {
            "mode": "off",
            "should_pitch": False,
            "max_options": 0,
            "min_options": 0,
            "frequency": "never",
            "policy": "never pitch proactive options; execute directly",
        }
    return {
        "mode": normalized,
        "should_pitch": True,
        "max_options": 3,
        "min_options": 2,
        "frequency": "open-ended-and-ambiguous" if normalized == "smart" else "most-turns",
        "policy": "pitch 2-3 concrete options with goal + recipe",
    }


def interaction_mode_directive(mode: Any = "pyramid", *, teammate: bool = False) -> str:
    """Prompt/context directive that enforces the selected human interaction boundary."""
    normalized = normalize_interaction_mode(mode)
    if normalized == "pyramid":
        if teammate:
            return (
                "[swarm] Interaction mode: PYRAMID (default). You are a teammate/subagent: "
                "subagents never message the human directly and never target to='human' or the human channel. "
                "Escalate Worker -> @lead -> @coordinator -> Primary; use hive_post only to @lead/@coordinator. "
                "needs_you is reserved for genuine product ambiguity or Tier-3 approvals and is raised by Primary."
            )
        return (
            "[swarm] Interaction mode: PYRAMID (default). Human interaction is strictly "
            "User <-> Primary <-> @coordinator: the human talks only to Primary; "
            "subagents never message the human directly. Escalations climb Worker -> @lead -> "
            "@coordinator -> Primary; Primary surfaces needs_you only on genuine product ambiguity or "
            "Tier-3 Outbox approvals and relays course corrections to @coordinator as one executive steer "
            "(update NORTH_STAR.md first)."
        )
    if teammate:
        return (
            "[swarm] Interaction mode: ROOM (opt-in). Direct human/group interaction is enabled: "
            "the human may address you directly via /swarm say @<agent|all> <message> or quote-reply, "
            "and you may reply directly in the group room. Keep decisions documented and escalate only "
            "genuine product ambiguity or Tier-3 approvals."
        )
    return (
        "[swarm] Interaction mode: ROOM (opt-in). Direct human/group interaction is enabled: "
        "the human may use /swarm say @<agent|all> <message>, direct quote-replies, and the live group "
        "composer with specialists; any agent may reply directly in the room. Decisions still follow the "
        "3-tier escalation path."
    )


def proactive_suggestions_directive(mode: Any = "off") -> str:
    """Prompt/context directive governing Primary's proactive 2-3 option pitches."""
    normalized = normalize_proactive_suggestions(mode)
    if normalized == "off":
        return (
            "[swarm] Concierge proactive suggestions: OFF. Do not pitch options or ask which recipe to use; "
            "execute the user's request directly."
        )
    if normalized == "frequent":
        return (
            "[swarm] Concierge proactive suggestions: FREQUENT. Primary proactively pitches 2-3 concrete "
            "options (goal + recipe) at most turns using hive_scope(action='capabilities', intent=..., query=...); "
            "keep each pitch to one short line and keep it skippable."
        )
    return (
        "[swarm] Concierge proactive suggestions: SMART. When a request is open-ended or ambiguous, "
        "Primary pitches 2-3 concrete options (goal + recipe) using hive_scope(action='capabilities', "
        "intent=..., query=...) before launching; keep it brief and skippable."
    )
