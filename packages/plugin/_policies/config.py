"""Plugin config choices/defaults, record-glob state, and string coercion.

Split out of the former monolithic ``policies.py``; the thin module facade
re-exports these names unchanged.
"""
from __future__ import annotations

import json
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
    "retention_days": 14,
    "swarm_model_tiers": {},
}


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
