"""Wave 28.5 — Manus-style recency-window goal recitation.

The engine keeps a tiny per-session tool-call counter and, every
``recitation_interval_calls`` completed tool calls (default ``5``, silent through 30 calls on an active Tier-1 scope, ``0 = off``) —
or immediately after a compaction / a ``> 12 KB`` spilled terminal output — renders
a crisp (``<= 160`` token) ``[COMPASS & FOCUS PULSE]`` from the live desk files:

* ``Primary``      -> ``NORTH_STAR.md`` active milestone + ``ledger.json`` pass count
* ``@coordinator`` -> ``coordinator/FOCUS.md`` + ``PLAN.json`` progress + blockers
* ``@lead``        -> ``WS_PLAN.md`` checklist/contracts + lane statuses
* ``Worker``       -> ``COMPASS.md`` objective/scope/escalation + ``CHECKLIST.json``
                      + ``Ruled-Out Dead Ends``

Pulses are returned as ephemeral ``{"context": ...}`` text by ``pre_llm_call``; this
module never mutates a system prompt or persisted history (KV-cache safe).
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any

try:
    from . import layout, ledger, lease_desk
except ImportError:  # pragma: no cover - flat fallback
    import layout  # type: ignore
    import ledger  # type: ignore
    import lease_desk  # type: ignore

#: Tier-1 silence (v31 Cut 2): on an active Tier-1 (lean direct) scope a normal short execution stays
#: pulse-free. The pulse window opens only once more than ``TIER1_SILENT_CALLS`` tool calls completed
#: (long-run drift insurance) or right after a context compaction. Non-Tier-1 seats keep the classic
#: cadence, and an operator who sets ``recitation_interval_calls`` explicitly opts every seat back in.
TIER1_SILENT_CALLS = 30
DEFAULT_RECITATION_INTERVAL_CALLS = 5
DEFAULT_REPEAT_ERROR_THRESHOLD = 4
DEFAULT_HANDOVER_MAX_ENTRIES = getattr(layout, "DEFAULT_HANDOVER_MAX_ENTRIES", 10)
DEFAULT_SPILL_THRESHOLD_CHARS = 12 * 1024
MAX_PULSE_TOKENS = 160

_CONFIG_LOCK = threading.RLock()
_OVERRIDES: dict[str, Any] = {}

_STATE_LOCK = threading.RLock()
_STATE: "OrderedDict[str, dict[str, Any]]" = OrderedDict()
_SPILL_LOCK = threading.RLock()
_SPILL_MARKERS: "OrderedDict[str, float]" = OrderedDict()
_MAX_SESSIONS = 2048


def note_spill_marker(key: str) -> None:
    """Remember that a >12KB terminal output spilled under *tool_call_id* / *task_id*."""
    k = str(key or "").strip()
    if not k:
        return
    with _SPILL_LOCK:
        _SPILL_MARKERS[k] = 1.0
        _SPILL_MARKERS.move_to_end(k)
        while len(_SPILL_MARKERS) > 512:
            _SPILL_MARKERS.popitem(last=False)


def consume_spill_marker(key: str) -> bool:
    k = str(key or "").strip()
    if not k:
        return False
    with _SPILL_LOCK:
        return _SPILL_MARKERS.pop(k, None) is not None


# ── config resolution (0 = off / unlimited) ──────────────────────────────────
def _plugin_module(name: str) -> Any:
    try:
        return layout._plugin_module(name)
    except Exception:
        return None


def _hermes_home() -> Path:
    pu = _plugin_module("path_utils")
    fn = getattr(pu, "hermes_home", None) if pu is not None else None
    if callable(fn):
        with contextlib.suppress(Exception):
            return Path(fn())
    raw = str(os.environ.get("HERMES_HOME") or "").strip()
    return Path(raw).expanduser() if raw else Path.home() / ".hermes"


def _yaml_overrides() -> dict[str, Any]:
    """Read ``plugins.hermes-swarm.config`` from ``$HERMES_HOME/config.yaml`` (fail-safe)."""
    path = _hermes_home() / "config.yaml"
    if not path.is_file():
        return {}
    try:
        import yaml  # type: ignore

        data = yaml.safe_load(path.read_text(encoding="utf-8", errors="replace")) or {}
        if isinstance(data, dict):
            plugins = data.get("plugins")
            if isinstance(plugins, dict):
                entry = plugins.get("hermes-swarm")
                if isinstance(entry, dict):
                    cfg = entry.get("config")
                    if isinstance(cfg, dict):
                        return cfg
                    return entry
    except Exception:
        pass
    return {}


def _ctx_overrides() -> dict[str, Any]:
    rs = _plugin_module("runtime_state")
    out: dict[str, Any] = {}
    if rs is None:
        return out
    with contextlib.suppress(Exception):
        rt_cfg = rs.get_runtime_config()
        if isinstance(rt_cfg, dict):
            out.update(rt_cfg)
    ctx = None
    with contextlib.suppress(Exception):
        ctx = rs.get_plugin_ctx()
    if ctx is None:
        return out
    getter = getattr(ctx, "get_config", None)
    if callable(getter):
        for key in (
            "recitation_interval_calls",
            "repeat_error_threshold",
            "log_spill_threshold_chars",
            "handover_max_entries",
        ):
            with contextlib.suppress(Exception):
                val = getter(key, None)
                if val is not None:
                    out.setdefault(key, val)
        for blob_key in ("plugins.hermes-swarm.config", "hermes-swarm"):
            with contextlib.suppress(Exception):
                blob = getter(blob_key, None)
                if isinstance(blob, dict):
                    for key in (
                        "recitation_interval_calls",
                        "repeat_error_threshold",
                        "log_spill_threshold_chars",
                        "handover_max_entries",
                    ):
                        if blob.get(key) is not None:
                            out.setdefault(key, blob[key])
    return out


def _clamp_int(value: Any, default: int) -> int:
    pu = _plugin_module("path_utils")
    fn = getattr(pu, "clamp_nonneg_int", None) if pu is not None else None
    if callable(fn):
        with contextlib.suppress(Exception):
            return int(fn(value, default, allow_zero_unlimited=True, max_val=None))
    if value is None or isinstance(value, bool):
        return max(0, int(default))
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return max(0, int(default))
    return max(0, parsed)


def _explicit_setting(name: str, env_names: tuple[str, ...] = ()) -> Any:
    """Raw operator-provided value for *name* (env / override / ctx / config.yaml), else ``None``."""
    candidates: list[str] = list(env_names) + [
        f"HERMES_SWARM_{name.upper()}",
        name.upper(),
    ]
    for env_name in candidates:
        raw = os.environ.get(env_name)
        if raw is not None and str(raw).strip() != "":
            return raw
    with _CONFIG_LOCK:
        if name in _OVERRIDES and _OVERRIDES[name] is not None:
            return _OVERRIDES[name]
    ctx = _ctx_overrides()
    if name in ctx and ctx[name] is not None:
        return ctx[name]
    yml = _yaml_overrides()
    if name in yml and yml[name] is not None:
        return yml[name]
    return None


def get_int_setting(name: str, default: int, *, env_names: tuple[str, ...] = ()) -> int:
    """Resolve an int setting from env / plugin ctx / runtime config / config.yaml / overrides.

    ``0`` is preserved as ``off`` / ``unlimited`` per the v28 contract.
    """
    raw = _explicit_setting(name, env_names)
    return _clamp_int(raw if raw is not None else default, default)


def set_setting(name: str, value: Any) -> None:
    """Test/operator override for one setting (``None`` clears it)."""
    with _CONFIG_LOCK:
        if value is None:
            _OVERRIDES.pop(name, None)
        else:
            _OVERRIDES[name] = value


def get_recitation_interval_calls() -> int:
    return get_int_setting("recitation_interval_calls", DEFAULT_RECITATION_INTERVAL_CALLS)


def recitation_interval_is_explicit() -> bool:
    """True when an operator configured ``recitation_interval_calls`` (opts out of Tier-1 silence)."""
    return _explicit_setting("recitation_interval_calls") is not None


def get_repeat_error_threshold() -> int:
    return get_int_setting("repeat_error_threshold", DEFAULT_REPEAT_ERROR_THRESHOLD)


def get_handover_max_entries() -> int:
    return get_int_setting("handover_max_entries", DEFAULT_HANDOVER_MAX_ENTRIES)


def get_spill_threshold_chars() -> int:
    return get_int_setting("log_spill_threshold_chars", DEFAULT_SPILL_THRESHOLD_CHARS)


# ── per-session tool-call window state ───────────────────────────────────────
def _new_state() -> dict[str, Any]:
    return {
        "count": 0,
        "last_pulse_count": 0,
        "force": False,
        "compaction": False,
        "spill": False,
        "pulses": 0,
        "scope_id": "",
        "seen_tcids": OrderedDict(),
    }


def _state_for(session_id: str) -> dict[str, Any]:
    sid = str(session_id or "").strip()
    st = _STATE.get(sid)
    if st is None:
        st = _new_state()
        _STATE[sid] = st
    _STATE.move_to_end(sid)
    while len(_STATE) > _MAX_SESSIONS:
        _STATE.popitem(last=False)
    return st


def reset_state(session_id: str | None = None) -> None:
    """Clear recitation counters (one session, or all when ``None``)."""
    with _STATE_LOCK:
        if session_id is None:
            _STATE.clear()
        else:
            _STATE.pop(str(session_id or "").strip(), None)
    if session_id is None:
        with _SPILL_LOCK:
            _SPILL_MARKERS.clear()


def bind_scope(session_id: str, scope_id: str) -> None:
    """Reset a session's window when it moves to a different scope (no cross-scope bleed)."""
    sid = str(session_id or "").strip()
    sc = str(scope_id or "").strip()
    if not sid or not sc:
        return
    with _STATE_LOCK:
        st = _state_for(sid)
        prev = str(st.get("scope_id") or "")
        if prev and prev != sc:
            fresh = _new_state()
            fresh["scope_id"] = sc
            _STATE[sid] = fresh
        else:
            st["scope_id"] = sc


def record_tool_call(session_id: str, tool_call_id: str = "") -> int:
    """Count one completed/attempted tool call; dedupe by ``tool_call_id`` when present."""
    sid = str(session_id or "").strip()
    if not sid:
        return 0
    tcid = str(tool_call_id or "").strip()
    with _STATE_LOCK:
        st = _state_for(sid)
        seen = st["seen_tcids"]
        if tcid:
            if tcid in seen:
                return int(st["count"])
            seen[tcid] = 1
            while len(seen) > 512:
                seen.popitem(last=False)
        st["count"] = int(st["count"]) + 1
        return int(st["count"])


def note_compaction(session_id: str, *, bus_root: Any = None) -> None:
    sid = str(session_id or "").strip()
    if not sid:
        return
    scope_id = ""
    with _STATE_LOCK:
        st = _state_for(sid)
        st["force"] = True
        st["compaction"] = True
        scope_id = str(st.get("scope_id") or "").strip()
    if scope_id:
        # Wave 30.1C: compaction is a disk-durable promotion point; flush the RAM brain.
        try:
            layout.note_scope_compaction(scope_id, bus_root=bus_root)
        except Exception:
            pass


def note_spill(session_id: str) -> None:
    sid = str(session_id or "").strip()
    if not sid:
        return
    with _STATE_LOCK:
        st = _state_for(sid)
        st["force"] = True
        st["spill"] = True


def maybe_take_pulse(session_id: str, *, tier1: bool = False) -> bool:
    """Return True when a recitation pulse is due for this session and consume the trigger.

    ``tier1=True`` marks an active Tier-1 (lean direct) scope, where a pulse is due only after a
    context compaction or once more than ``TIER1_SILENT_CALLS`` tool calls completed since the last
    pulse (a bare >12KB spill is not enough). An explicitly configured
    ``recitation_interval_calls`` overrides the silence; every other seat keeps the classic cadence.
    """
    sid = str(session_id or "").strip()
    if not sid:
        return False
    interval = get_recitation_interval_calls()
    silent = bool(tier1) and not recitation_interval_is_explicit()
    if silent:
        interval = max(interval, TIER1_SILENT_CALLS + 1)
    with _STATE_LOCK:
        st = _state_for(sid)
        forced = bool(st.get("force"))
        if forced and silent and not st.get("compaction"):
            # Tier-1 silence: a bare spill (already digested by the output middleware) is not a pulse.
            st["force"] = False
            st["spill"] = False
            forced = False
        if not forced:
            if interval <= 0:
                return False
            if (int(st["count"]) - int(st["last_pulse_count"])) < interval:
                return False
        st["force"] = False
        st["compaction"] = False
        st["spill"] = False
        st["last_pulse_count"] = int(st["count"])
        st["pulses"] = int(st["pulses"]) + 1
        return True


# ── markdown / pulse helpers ─────────────────────────────────────────────────
_HEADING_RE = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
_BULLET_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+(.*\S)\s*$")
_CHECKBOX_RE = re.compile(r"^\s*[-*+]\s*\[([ xX])\]\s*(.*\S)\s*$")
_EMPTY_MARKERS = ("(none recorded", "(none yet", "(no findings", "(no evidence", "(unassigned)", "(state the", "(workstream checklist)", "(deliverable objective", "(anything outside")


def _flat(text: Any, limit: int = 160) -> str:
    s = " ".join(str(text or "").split())
    if len(s) <= limit:
        return s
    return s[: max(0, limit - 1)].rstrip() + "…"


def _section_lines(text: Any, names: tuple[str, ...]) -> list[str]:
    wanted = tuple(n.lower() for n in names)
    out: list[str] = []
    collecting = False
    for raw in str(text or "").splitlines():
        line = raw.rstrip()
        m = _HEADING_RE.match(line)
        if m:
            title = m.group(2).strip().strip(":").strip().lower()
            collecting = any(n in title for n in wanted)
            continue
        if not collecting:
            continue
        bm = _BULLET_RE.match(line)
        val = bm.group(1).strip() if bm else line.strip()
        if not val or val.startswith("<!--"):
            continue
        low = val.lower()
        if any(low.startswith(marker) for marker in _EMPTY_MARKERS) or layout.is_placeholder_text(val):
            continue
        out.append(val)
    return out


def _first_section_line(text: Any, names: tuple[str, ...], limit: int = 140) -> str:
    lines = _section_lines(text, names)
    return _flat(lines[0], limit) if lines else ""


def _dead_ends_from_text(text: Any) -> list[str]:
    return _section_lines(
        text,
        ("ruled-out dead ends", "ruled out dead ends", "dead ends"),
    )


def _read_text(path: Any, default: str = "") -> str:
    try:
        return layout.read_text(path, default)
    except Exception:
        try:
            return Path(path).read_text(encoding="utf-8", errors="replace")
        except Exception:
            return default


def _read_json(path: Any, default: Any = None) -> Any:
    try:
        return layout.read_json(path, default)
    except Exception:
        try:
            return json.loads(Path(path).read_text(encoding="utf-8"))
        except Exception:
            return default


def estimate_tokens(text: Any) -> int:
    s = str(text or "")
    if not s.strip():
        return 0
    return max((len(s) + 3) // 4, len(re.findall(r"\S+", s)))


def cap_tokens(text: Any, max_tokens: int = MAX_PULSE_TOKENS) -> str:
    """Trim to a conservative ``max_tokens`` ceiling (4 chars/token and whitespace words)."""
    s = str(text or "").strip()
    if estimate_tokens(s) <= max_tokens:
        return s
    char_cap = max(16, int(max_tokens) * 4)
    out = s[:char_cap]
    words = out.split()
    if len(words) > max_tokens:
        out = " ".join(words[: max(1, max_tokens - 1)])
    if len(out) > char_cap:
        out = out[:char_cap]
    if out.endswith("…"):
        return out
    return out.rstrip(" ,;·-") + "…"


def classify_role_kind(
    role_profile: Any = "",
    role_name: Any = "",
    *,
    is_owner: bool = False,
    has_member: bool = False,
) -> str:
    """Classify a seat as ``primary`` / ``coordinator`` / ``lead`` / ``worker`` / ``helper``."""
    prof = str(role_profile or "").strip().lower().lstrip("@")
    name = str(role_name or "").strip().lower().lstrip("@")
    blob = f"{prof} {name}".strip()
    if not has_member and is_owner:
        return "primary"
    if not blob:
        return "primary" if is_owner else "worker"
    if "coordinator" in blob or "orchestrator" in blob:
        return "coordinator"
    if blob.startswith("lead") or " lead" in blob or blob.endswith("lead") or "workstream-lead" in blob:
        return "lead"
    try:
        if layout.is_helper_role(prof or name):
            return "helper"
    except Exception:
        pass
    if not has_member and is_owner:
        return "primary"
    return "worker"


# ── desk-file readers ────────────────────────────────────────────────────────
def _primary_pulse(project_root: str) -> list[str]:
    brain = layout.resolve_brain_dir(project_root) if project_root else None
    north = ""
    ledger_counts = ""
    if brain is not None:
        north_txt = _read_text(brain / layout.NORTH_STAR_FILENAME)
        north = _first_section_line(north_txt, ("current milestone horizon", "vision"), limit=130)
        if not north:
            for line in north_txt.splitlines():
                s = line.strip()
                if s and not s.startswith(("#", "<!--", "Primary session:", "Domain:")):
                    north = _flat(s, 130)
                    break
        try:
            summary = ledger.ledger_summary(brain)
            total = int(summary.get("total") or 0)
            passes = int(summary.get("passes") or 0)
            pending = list(summary.get("pending_ids") or [])[:4]
            if total > 0:
                ledger_counts = f"{passes}/{total} verified" + (
                    f" (next: {', '.join(pending)})" if pending else ""
                )
        except Exception:
            items = _read_json(brain / layout.LEDGER_FILENAME, [])
            if isinstance(items, list) and items:
                passed = sum(1 for it in items if isinstance(it, dict) and it.get("passes"))
                ledger_counts = f"{passed}/{len(items)} verified"
    lines = ["[COMPASS & FOCUS PULSE] Primary"]
    if north:
        lines.append(f"North Star: {north}")
    if ledger_counts:
        lines.append(f"Ledger: {ledger_counts}")
    lines.append("Seat: Vision & Planning while a swarm runs — steer @coordinator; do not code/build solo.")
    return lines


def _coordinator_pulse(mission_dir: str, scope: Any = None) -> list[str]:
    coord = Path(mission_dir) / layout.COORDINATOR_DIRNAME if mission_dir else None
    focus = ""
    blockers: list[str] = []
    plan_summary = ""
    if coord is not None:
        focus_txt = _read_text(coord / layout.FOCUS_FILENAME)
        focus = _first_section_line(focus_txt, ("active wave objective", "objective"), limit=130)
        blockers = _section_lines(focus_txt, ("critical-path blockers", "blockers"))[:2]
        plan = _read_json(coord / layout.PLAN_FILENAME, {})
        if isinstance(plan, dict):
            wss = plan.get("workstreams") or []
            steps = plan.get("steps") or []
            plen = len(steps) if isinstance(steps, (list, tuple)) else 0
            plan_summary = f"{len(wss) if isinstance(wss, (list, tuple)) else 0} workstreams · {plen} plan steps"
    if not focus and isinstance(scope, dict):
        raw_anchor = scope.get("vision_anchor_json") or scope.get("vision_anchor") or ""
        if isinstance(raw_anchor, str):
            with contextlib.suppress(Exception):
                parsed = json.loads(raw_anchor)
                if isinstance(parsed, dict):
                    focus = _flat(parsed.get("goal") or parsed.get("objective") or "", 130)
                elif parsed:
                    focus = _flat(parsed, 130)
        elif isinstance(raw_anchor, dict):
            focus = _flat(raw_anchor.get("goal") or raw_anchor.get("objective") or "", 130)
        elif raw_anchor:
            focus = _flat(raw_anchor, 130)
    lines = ["[COMPASS & FOCUS PULSE] @coordinator"]
    if focus:
        lines.append(f"Focus: {focus}")
    if plan_summary:
        lines.append(f"Plan: {plan_summary}")
    if blockers:
        lines.append("Blockers: " + " | ".join(_flat(x, 70) for x in blockers))
    lines.append("Delegate low-level debugging — spawn/steer @debugger/@devops/@coder; avoid solo work.")
    return lines


def _lead_pulse(workstream_dir: str, *, lane_statuses: str = "") -> list[str]:
    ws = Path(workstream_dir) if workstream_dir else None
    checklist_done = 0
    checklist_total = 0
    first_pending = ""
    contracts = ""
    if ws is not None:
        plan_txt = _read_text(ws / layout.WS_PLAN_FILENAME)
        for raw in plan_txt.splitlines():
            m = _CHECKBOX_RE.match(raw)
            if not m:
                continue
            checklist_total += 1
            if m.group(1).lower() == "x":
                checklist_done += 1
            elif not first_pending:
                first_pending = _flat(m.group(2), 76)
        contracts = _first_section_line(plan_txt, ("interface contracts", "contracts"), limit=120)
    lines = ["[COMPASS & FOCUS PULSE] @lead"]
    if checklist_total:
        pend = f"; next: {first_pending}" if first_pending else ""
        lines.append(f"WS plan: {checklist_done}/{checklist_total} checklist done{pend}")
    if contracts:
        lines.append(f"Contracts: {contracts}")
    if lane_statuses:
        lines.append(f"Lanes: {_flat(lane_statuses, 120)}")
    lines.append("Keep interface contracts signed and report blockers to @coordinator.")
    return lines


def _worker_pulse(lease_dir: str, *, is_helper: bool = False, ram_view: dict[str, Any] | None = None, ram_mode: bool = False) -> list[str]:
    lease = Path(lease_dir) if lease_dir else None
    objective = ""
    allowed = ""
    report_to = ""
    dead: list[str] = []
    done_n = total = 0
    remaining: list[str] = []
    if ram_view:
        ram_mode = True
        objective = _flat(str(ram_view.get("objective") or ""), 120)
        allowed = _flat("; ".join(str(p) for p in (ram_view.get("allowed_paths") or []) if str(p or "").strip()), 110)
        report_to = _flat(str(ram_view.get("reporting_line") or ""), 70)
        dead = list(dict.fromkeys(str(d) for d in (ram_view.get("dead_ends") or []) if str(d or "").strip()))
        items = [it for it in (ram_view.get("checklist") or []) if isinstance(it, dict)]
        if items:
            total = len(items)
            done_n = sum(1 for it in items if it.get("done"))
            remaining = [str(it.get("item") or "").strip() for it in items if not it.get("done") and str(it.get("item") or "").strip()]
    elif lease is not None:
        compass = _read_text(lease / layout.COMPASS_FILENAME)
        objective = _first_section_line(
            compass, ("my exact deliverable objective", "deliverable objective"), limit=120
        )
        allowed_lines = _section_lines(
            compass, ("my allowed paths", "allowed paths", "remote ssh target"), 
        )
        allowed = _flat("; ".join(allowed_lines), 110)
        report_lines = _section_lines(compass, ("my reporting line", "reporting line"))
        report_to = _flat(report_lines[0], 70) if report_lines else ""
        dead = _dead_ends_from_text(compass)
        notes_txt = _read_text(lease / layout.NOTES_FILENAME)
        for item in _dead_ends_from_text(notes_txt):
            if item not in dead:
                dead.append(item)
        try:
            items = lease_desk.read_checklist(lease)
        except Exception:
            items = []
        if items:
            total = len(items)
            done_n = sum(1 for it in items if it.get("done"))
            remaining = [str(it.get("item") or "").strip() for it in items if not it.get("done") and str(it.get("item") or "").strip()]
    label = "Helper" if is_helper else "Worker"
    lines = [f"[COMPASS & FOCUS PULSE] {label}"]
    if objective:
        lines.append(f"Objective: {objective}")
    if allowed:
        lines.append(f"Scope: {allowed}")
    if report_to:
        lines.append(f"Escalate to: {report_to}")
    if total:
        rem = f"; remaining: {'; '.join(remaining[:2])}" if remaining else ""
        lines.append(f"Checklist: {done_n}/{total} done{rem}")
    if dead:
        lines.append("Ruled-Out Dead Ends: " + " | ".join(_flat(d, 70) for d in dead[:2]))
    if not objective and not total and not dead:
        if ram_mode:
            lines.append("Brain is RAM-first: objective and checklist are injected automatically; no COMPASS/CHECKLIST/NOTES scratchpad files exist.")
        else:
            lines.append("Read COMPASS.md and CHECKLIST.json before continuing; log dead ends in NOTES.md.")
    elif ram_mode:
        lines.append("Brain (RAM-first): state is injected live — do not read/write COMPASS.md, CHECKLIST.json, or NOTES.md files.")
    return lines


def build_pulse(
    role_kind: str = "worker",
    *,
    project_root: str = "",
    mission_dir: str = "",
    lease_dir: str = "",
    workstream_dir: str = "",
    scope: Any = None,
    member: Any = None,
    step: Any = None,
    lane_statuses: str = "",
    is_helper: bool = False,
) -> str:
    """Render a compact ``<= 160`` token ``[COMPASS & FOCUS PULSE]`` for the seat."""
    kind = str(role_kind or "worker").strip().lower()
    ram_view: dict[str, Any] = {}
    ram_mode = False
    if kind in ("worker", "helper"):
        scope_id = ""
        step_id: Any = None
        lane_key = ""
        role_hint = ""
        if isinstance(scope, dict):
            scope_id = str(scope.get("scope_id") or "").strip()
        if isinstance(step, dict):
            step_id = step.get("step_id")
            lane_key = str(step.get("lane_key") or step.get("name") or "").strip()
            role_hint = str(step.get("role_profile") or "").strip()
            if not scope_id:
                scope_id = str(step.get("scope_id") or "").strip()
        if isinstance(member, dict) and not scope_id:
            scope_id = str(member.get("scope_id") or "").strip()
        if isinstance(member, dict) and not lane_key:
            lane_key = str(member.get("role_name") or "").strip()
        lease_ok = bool(lease_dir) and Path(lease_dir).is_dir()
        if scope_id:
            with contextlib.suppress(Exception):
                ram_mode = layout.resolve_scope_storage_mode(scope_id) == "ram_ephemeral"
            if ram_mode or not lease_ok:
                with contextlib.suppress(Exception):
                    ram_view = layout.ram_brain_view(scope_id, step_id=step_id, role=role_hint, lane_key=lane_key)
    if kind == "primary":
        lines = _primary_pulse(project_root)
    elif kind == "coordinator":
        lines = _coordinator_pulse(mission_dir, scope=scope)
    elif kind == "lead":
        lines = _lead_pulse(workstream_dir, lane_statuses=lane_statuses)
    elif kind == "helper":
        lines = _worker_pulse(lease_dir, is_helper=True, ram_view=ram_view or None, ram_mode=ram_mode)
    else:
        lines = _worker_pulse(lease_dir, is_helper=is_helper, ram_view=ram_view or None, ram_mode=ram_mode)
    return cap_tokens("\n".join(line for line in lines if str(line or "").strip()), MAX_PULSE_TOKENS)


__all__ = [
    "DEFAULT_RECITATION_INTERVAL_CALLS",
    "DEFAULT_REPEAT_ERROR_THRESHOLD",
    "DEFAULT_SPILL_THRESHOLD_CHARS",
    "MAX_PULSE_TOKENS",
    "TIER1_SILENT_CALLS",
    "recitation_interval_is_explicit",
    "bind_scope",
    "build_pulse",
    "cap_tokens",
    "classify_role_kind",
    "consume_spill_marker",
    "estimate_tokens",
    "get_handover_max_entries",
    "get_int_setting",
    "get_recitation_interval_calls",
    "get_repeat_error_threshold",
    "get_spill_threshold_chars",
    "maybe_take_pulse",
    "note_compaction",
    "note_spill",
    "note_spill_marker",
    "record_tool_call",
    "reset_state",
    "set_setting",
]
