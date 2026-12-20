"""Wave 28.16 — ``@kaizen``: swarm-wise tuning with the *PROTEA* fault locator.

``@kaizen`` wakes only after a run signals wasted turns, conflicts or spins.
It traces the failure backward with :mod:`fault_locator` (PROTEA) to find the
earliest upstream step that dropped a fact/constraint, then proposes a small
``rsi_hints`` block in ``.swarm/project.yaml`` (coupling / mode / route hints)
for that role. The proposal still has to pass ``@warden`` and the canary
ledger; this module never writes the file itself.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

try:
    from . import canary_ledger, fault_locator, warden
except ImportError:  # pragma: no cover - flat fallback
    import canary_ledger  # type: ignore
    import fault_locator  # type: ignore
    import warden  # type: ignore

TARGET_PATH = ".swarm/project.yaml"
TARGET_PATHS = (".swarm/project.yaml", ".swarm/project.yml")


def _as_int(value: Any) -> int:
    if isinstance(value, bool):
        return int(value)
    try:
        return max(0, int(float(value)))
    except (TypeError, ValueError):
        return 0


import re as _re

_SAFE_YAML_KEY_RE = _re.compile(r"^[A-Za-z0-9_.-]+$")


def _yaml_key(key: Any) -> str:
    """Serialize a YAML mapping key safely (prevents newline/colon key injection)."""
    raw = str(key or "").strip()
    if raw and _SAFE_YAML_KEY_RE.match(raw):
        return raw
    # Strip control chars / newlines and always JSON-quote non-identifier keys.
    cleaned = _re.sub(r"[\x00-\x1f\x7f]+", " ", raw).strip()
    return json.dumps(cleaned or "unknown", ensure_ascii=False)


def _scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return json.dumps(str(value), ensure_ascii=False)


def build_hints(event: Mapping[str, Any] | None, fault: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Derive ``coupling`` / ``mode`` / ``routes`` hints from a failure event."""
    ev = event if isinstance(event, Mapping) else {}
    hints: dict[str, Any] = {}

    conflicts = _as_int(ev.get("conflicts"))
    if conflicts > 0 or _as_int(ev.get("claim_conflicts")) > 0:
        hints["coupling"] = "strict"

    spins = _as_int(ev.get("spins"))
    wasted = _as_int(ev.get("wasted_turns"))
    retries = _as_int(ev.get("retries"))
    if spins > 0 or wasted > 0 or retries >= 2:
        hints["mode"] = "sequential_checkpointed"
    elif _as_int(ev.get("failed_attempts")) > 0 or _as_int(ev.get("failed_steps")) > 0:
        hints["mode"] = "checkpointed"

    routes: dict[str, str] = {}
    explicit_routes = ev.get("routes")
    if isinstance(explicit_routes, Mapping):
        for role, tier in explicit_routes.items():
            rk = _re.sub(r"[\x00-\x1f\x7f]+", " ", str(role or "")).strip()
            tk = str(tier or "").strip()
            if rk and tk and _SAFE_YAML_KEY_RE.match(rk):
                routes[rk] = tk
    fault_role = ""
    if isinstance(fault, Mapping):
        fault_role = _re.sub(r"[\x00-\x1f\x7f]+", " ", str(fault.get("role") or "")).strip()
        if not fault_role and fault.get("fault_step_id") is not None:
            fault_role = _re.sub(r"[\x00-\x1f\x7f]+", " ", str(ev.get("fault_role") or "")).strip()
    if fault_role and not _SAFE_YAML_KEY_RE.match(fault_role):
        fault_role = ""
    if fault_role:
        routes.setdefault(fault_role, "reasoning")
    fault_metrics = _as_int(ev.get("failed_step_attempt"))
    if fault_metrics > 1 and fault_role:
        routes[fault_role] = "reasoning"
    if routes:
        hints["routes"] = routes

    # Explicit caller hints always win.
    if isinstance(ev.get("coupling"), str) and ev["coupling"].strip():
        hints["coupling"] = ev["coupling"].strip()
    if isinstance(ev.get("mode"), str) and ev["mode"].strip():
        hints["mode"] = ev["mode"].strip()
    return hints


def render_hints_block(hints: Mapping[str, Any]) -> str:
    """Render the ``rsi_hints`` YAML block deterministically."""
    lines = ["rsi_hints:"]
    for key in sorted(hints):
        value = hints[key]
        k_out = _yaml_key(key)
        if isinstance(value, Mapping):
            if not value:
                continue
            lines.append(f"  {k_out}:")
            for sub in sorted(value):
                lines.append(f"    {_yaml_key(sub)}: {_scalar(value[sub])}")
        else:
            lines.append(f"  {k_out}: {_scalar(value)}")
    return "\n".join(lines) + "\n"


def merge_project_yaml(existing_text: Any, hints: Mapping[str, Any]) -> str:
    """Return *existing_text* with its top-level ``rsi_hints`` block replaced/added."""
    text = str(existing_text or "")
    if not isinstance(hints, Mapping) or not hints:
        return text
    block = render_hints_block(hints)
    lines = text.splitlines(keepends=True)
    start = None
    for idx, line in enumerate(lines):
        if line.strip() == "rsi_hints:" and not line[:1].isspace():
            start = idx
            break
    if start is not None:
        end = start + 1
        while end < len(lines):
            stripped = lines[end].strip()
            if stripped and not lines[end][:1].isspace() and not stripped.startswith("#"):
                break
            if stripped.startswith("#") and not lines[end][:1].isspace():
                break
            end += 1
        # Keep a single trailing blank line only if the replacement removed it.
        replacement = [block] if end >= len(lines) or lines[end].strip() == "" else [block, "\n"]
        new_text = "".join(lines[:start] + replacement + lines[end:])
    else:
        stripped = text.rstrip("\n")
        if stripped:
            new_text = stripped + "\n\n" + block
        else:
            new_text = "# Project swarm configuration — RSI hints tuned by @kaizen\n" + block
    if not new_text.endswith("\n"):
        new_text += "\n"
    return new_text


def _project_root(event: Mapping[str, Any], project_root: Any) -> str:
    raw = project_root or event.get("project_root") or event.get("root") or ""
    if not raw:
        return ""
    return str(Path(os.fspath(raw)).expanduser().resolve())


def propose(event: Mapping[str, Any] | None, project_root: Any = None, *, config: Mapping[str, Any] | None = None) -> dict[str, Any] | None:
    """Build the ``.swarm/project.yaml`` proposal for *event* (or ``None``)."""
    ev = event if isinstance(event, Mapping) else {}
    root = _project_root(ev, project_root)
    steps = ev.get("steps") or ev.get("prior_steps") or []
    fault = fault_locator.locate_fault(
        steps,
        failed_step_id=ev.get("failed_step_id"),
        dropped_constraint=ev.get("dropped_constraint"),
        required_facts=ev.get("required_facts"),
    )
    hints = build_hints(ev, fault)
    if not hints:
        return None
    target_rel = TARGET_PATH
    existing = ""
    if root:
        for cand in TARGET_PATHS:
            path = canary_ledger.resolve_steward_path(root, cand)
            if path is not None and path.is_file():
                try:
                    existing = path.read_text(encoding="utf-8")
                    target_rel = cand
                    break
                except OSError:
                    existing = ""
    new_text = merge_project_yaml(existing, hints)
    if new_text == existing:
        return None
    summary_bits = [f"{k}={v}" for k, v in sorted(hints.items()) if not isinstance(v, Mapping)]
    return {
        "steward": "kaizen",
        "kind": "edit",
        "target_path": target_rel,
        "content": new_text,
        "summary": "tune project.yaml hints: " + (", ".join(summary_bits) or "routes"),
        "trust_tier": "workspace",
        "source": "steward:kaizen",
        "tainted": False,
        "current_content": existing,
        "metadata": {
            "hints": hints,
            "fault": fault,
            "fault_step_id": fault.get("fault_step_id"),
            "dropped": list(fault.get("dropped") or []),
            "protea": "backward_fault_locator",
            "scope_id": str(ev.get("scope_id") or ""),
        },
        "baseline_metrics": dict(ev.get("baseline_metrics") or {}),
    }


def run(event: Mapping[str, Any] | None = None, project_root: Any = None, *, ctx: Any = None, config: Mapping[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:
    """Steward handler: diagnose with PROTEA and return a proposal (never writes)."""
    ev = event if isinstance(event, Mapping) else {}
    try:
        proposal = propose(ev, project_root, config=config)
    except Exception as exc:  # pragma: no cover - fail-safe
        return {"ok": False, "steward": "kaizen", "proposal": None, "error": str(exc)}
    steps = ev.get("steps") or ev.get("prior_steps") or []
    fault = fault_locator.locate_fault(
        steps,
        failed_step_id=ev.get("failed_step_id"),
        dropped_constraint=ev.get("dropped_constraint"),
        required_facts=ev.get("required_facts"),
    )
    hints = build_hints(ev, fault)
    return {
        "ok": True,
        "steward": "kaizen",
        "proposal": proposal,
        "proposals": [proposal] if proposal else [],
        "fault": fault,
        "hints": hints,
    }


def diagnose(event: Mapping[str, Any] | None, project_root: Any = None) -> dict[str, Any]:
    """Convenience wrapper: PROTEA-locate the fault for *event*'s steps."""
    ev = event if isinstance(event, Mapping) else {}
    return fault_locator.locate_fault(
        ev.get("steps") or ev.get("prior_steps") or [],
        failed_step_id=ev.get("failed_step_id"),
        dropped_constraint=ev.get("dropped_constraint"),
        required_facts=ev.get("required_facts"),
    )


def _unquote_yaml_scalar(raw: str) -> Any:
    text = raw.strip()
    if not text:
        return ""
    if text.lower() == "true":
        return True
    if text.lower() == "false":
        return False
    if text.startswith('"') and text.endswith('"'):
        try:
            return json.loads(text)
        except ValueError:
            return text[1:-1]
    if text.startswith("'") and text.endswith("'") and len(text) >= 2:
        return text[1:-1]
    try:
        if "." in text:
            return float(text)
        return int(text)
    except ValueError:
        return text


def parse_hints_block(text: Any) -> dict[str, Any]:
    """Parse the top-level ``rsi_hints:`` YAML block without third-party dependencies."""
    raw = str(text or "")
    if not raw.strip():
        return {}
    lines = raw.splitlines()
    start = None
    for idx, line in enumerate(lines):
        if line.strip() == "rsi_hints:" and not line[:1].isspace():
            start = idx
            break
    if start is None:
        return {}
    hints: dict[str, Any] = {}
    current_sub: str | None = None
    sub_indent: int = 0
    for line in lines[start + 1 :]:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent == 0:
            break
        if ":" not in stripped:
            continue
        key, _, val = stripped.partition(":")
        key = key.strip()
        val = val.strip()
        if current_sub is not None and indent > sub_indent:
            sub_map = hints.setdefault(current_sub, {})
            if isinstance(sub_map, dict):
                sub_map[key] = str(_unquote_yaml_scalar(val))
            continue
        current_sub = None
        if not val:
            hints[key] = {}
            current_sub = key
            sub_indent = indent
        else:
            hints[key] = _unquote_yaml_scalar(val)
    return {k: v for k, v in hints.items() if v != {} and v != ""}


def load_hints(project_root: Any) -> dict[str, Any]:
    """Read and parse persisted ``rsi_hints`` from unified Steward state storage."""
    if not project_root:
        return {}
    try:
        root = str(Path(os.fspath(project_root)).expanduser().resolve())
    except (OSError, TypeError, ValueError):
        return {}
    for cand in TARGET_PATHS:
        content = canary_ledger.read_steward_text(root, cand)
        if content:
            parsed = parse_hints_block(content)
            if parsed:
                return parsed
    return {}


_ALLOWED_LAUNCH_HINT_KEYS = ("coupling", "mode", "routes")


def load_kaizen_hints_for_launch(
    project_root: Any,
    *,
    config: Mapping[str, Any] | None = None,
    rsi_mode: Any = None,
    explicit_overrides: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Return bounded ``@kaizen`` soft-default hints for ``hive_scope(action='launch')``.

    Gated strictly on ``rsi_mode == 'active'`` (``'canary_auto'``): returns ``{}``
    in ``'off'`` and ``'shadow'`` (``'propose_only'``) modes. Never overrides any
    key explicitly supplied by the user/CLI in *explicit_overrides*. Never raises.
    """
    try:
        resolved_mode = warden.resolve_rsi_mode(rsi_mode, config=config)
        if resolved_mode != "canary_auto":
            return {}
        raw = load_hints(project_root)
        if not raw:
            return {}
        overrides = explicit_overrides if isinstance(explicit_overrides, Mapping) else {}
        out: dict[str, Any] = {}
        for key in _ALLOWED_LAUNCH_HINT_KEYS:
            if key not in raw:
                continue
            ov = overrides.get(key)
            if ov not in (None, "", {}):
                continue
            val = raw[key]
            if key == "routes":
                if isinstance(val, Mapping):
                    clean_routes = {
                        str(r).strip(): str(t).strip()[:48]
                        for r, t in list(val.items())[:16]
                        if str(r).strip() and str(t).strip()
                    }
                    if clean_routes:
                        out["routes"] = clean_routes
            else:
                text = str(val or "").strip()[:64]
                if text:
                    out[key] = text
        return out
    except Exception:  # pragma: no cover - fail-safe
        return {}
