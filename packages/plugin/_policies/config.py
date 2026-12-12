"""Plugin config choices/defaults, record-glob state, and string coercion.

Split out of the former monolithic ``policies.py``; the thin module facade
re-exports these names unchanged.
"""
from __future__ import annotations

import json
import re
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
    # Profile presets (P3…P128) plus `auto` (size the team from the goal at launch):
    # the presets mirror ``_bus.profiles.PROFILE_NAMES`` and `auto` is
    # ``_bus.profiles.AUTO_PROFILE``; tests/test_v25_profiles.py enforces the lockstep.
    "profile": ("auto", "P3", "P5", "P7", "P9", "P12", "P16", "P24", "P32", "P48", "P64", "P128"),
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
    "default_epoch_cap": 10,
    "auto_model_routing": False,
    "notify_on_complete": True,
    "isolation_mode": "auto",
    "tier3_overnight_policy": "queue",
    "oracle_anti_tamper": True,
    "playbooks_opt_in": False,
    "enable_flamegraph_spans": True,
    "dynamic_topology_morph": True,
    "record_globs": "",
    "activation_mode": "dynamic",
    "claims_enforce": "auto",
    "profile": "P5",
    "retention_days": 14,
    "swarm_model_tiers": {},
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


MANIFEST_VERSION_FALLBACK = "25.0.0"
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
