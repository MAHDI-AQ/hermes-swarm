"""Canonical human-readable launch receipts and swarm notice formatting (COPY-01).

Two distinct surfaces share this module so formatting stays consistent:

1. **User-visible receipts/notices** (``internal_header=False`` or
   :func:`format_launch_receipt`): plain, jargon-free text with raw internal
   tags (``scope=``, ``msg_id=``, ``kind=``, ``final=1``, ``rule=``, and
   leading ``[System note: swarm ...]`` headers) stripped.
2. **Internal background wakes** (``format_swarm_notice(..., internal_header=True)``):
   preserves the exact ``[System note: swarm ...]`` header prefix so Hermes's
   ``title_generator`` skips background wakes (see ``tests/test_v10_next_level.py``).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any

# Matches internal wake headers emitted by the runtime or legacy callers.
_INTERNAL_HEADER_RE = re.compile(
    r"^\s*(?:"
    r"\[System note:\s*swarm\b[^\]]*\]"
    r"|<!--\s*swarm\b[^>]*-->"
    r"|\[swarm-notice\b[^\]]*\]"
    r")\s*",
    re.IGNORECASE,
)

# Inline raw technical key=value clutter that should never leak into user-visible receipts.
_RAW_TAG_RE = re.compile(
    r"(?:^|\s)(?:scope|msg_id|step|kind|final|rule)=[^\s\]>;,]+",
    re.IGNORECASE,
)

_WHITESPACE_RE = re.compile(r"[ \t]{2,}")


def _default_flat(value: Any, limit: int = 90) -> str:
    text = " ".join(str(value or "").split())
    if limit > 0 and len(text) > limit:
        return text[: max(1, limit - 1)].rstrip() + "…"
    return text


def sanitize_receipt_text(text: Any, *, limit: int = 0, flat_fn: Callable[[Any, int], str] | None = None) -> str:
    """Strip internal swarm header prefixes and raw ``key=value`` clutter for user display."""
    raw = str(text or "")
    cleaned = _INTERNAL_HEADER_RE.sub("", raw)
    cleaned = _RAW_TAG_RE.sub(" ", cleaned)
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip()
    if limit > 0:
        if flat_fn is not None:
            return flat_fn(cleaned, limit).strip()
        return _default_flat(cleaned, limit).strip()
    return cleaned


def format_swarm_notice(
    message: Any,
    *,
    scope_id: str = "",
    msg_id: int = 0,
    step_id: int = 0,
    kind: str = "",
    final: bool = False,
    rule: str = "",
    internal_header: bool = True,
) -> str:
    """Format a swarm notice for either internal wake delivery or user-visible display.

    - ``internal_header=True`` (default): emits the Hermes-titler-safe
      ``[System note: swarm ...]\\n<body>`` prefix so background wakes are never
      mistaken for user chat titles.
    - ``internal_header=False``: strips internal headers and raw ``scope=``,
      ``msg_id=``, ``kind=``, ``final=1``, and ``rule=`` metadata into clean
      user-facing text.
    """
    body = str(message or "").strip()
    if not internal_header:
        lines = [sanitize_receipt_text(line) for line in _INTERNAL_HEADER_RE.sub("", body).splitlines()]
        lines = [ln for ln in lines if ln]
        return "\n".join(lines)

    # Preserve exact token order expected by ``_parse_swarm_notice`` / ``_parse_swarm_notice_details``.
    parts = ["swarm"]
    sid = str(scope_id or "").strip()
    if sid:
        parts.append(f"scope={sid}")
    if int(msg_id or 0) > 0:
        parts.append(f"msg_id={int(msg_id)}")
    if int(step_id or 0) > 0:
        parts.append(f"step={int(step_id)}")
    if final:
        parts.append("final=1")
    clean_kind = str(kind or "").strip()
    if clean_kind:
        parts.append(f"kind={clean_kind}")
    clean_rule = str(rule or "").strip()
    if clean_rule:
        parts.append(f"rule={clean_rule}")
    header = f"[System note: {' '.join(parts)}]"
    clean_body = _INTERNAL_HEADER_RE.sub("", body).strip()
    return f"{header}\n{clean_body}" if clean_body else header


def format_launch_receipt(
    *,
    goal: str,
    profile: str = "",
    seats: int = 0,
    lanes: Sequence[str] | None = None,
    planned_count: int = 0,
    preflight: Mapping[str, Any] | None = None,
    judges: Sequence[str] | None = None,
    workflow: str = "",
    topology: str = "",
    run_mode: str = "",
    workspace_line: str = "",
    primary_handoff: bool = False,
    flat_fn: Callable[[Any, int], str] | None = None,
) -> str:
    """Format a clean, jargon-free user-visible launch receipt."""
    goal_text = sanitize_receipt_text(goal, limit=90, flat_fn=flat_fn) or "this session's current work"
    clean_topology = sanitize_receipt_text(topology)
    clean_mode = sanitize_receipt_text(run_mode).lower()
    clean_workflow = sanitize_receipt_text(workflow)

    if primary_handoff:
        lines = [
            "hermes-swarm: swarm launch queued",
            f"  ✓ Goal — {goal_text}",
        ]
        clean_ws = sanitize_receipt_text(workspace_line)
        if clean_ws:
            lines.append(f"  ✓ Workspace — {clean_ws}")
        if clean_topology:
            lines.append(f"  ✓ Topology — {clean_topology} (this run)")
        if clean_mode in ("room", "pyramid"):
            lines.append(f"  ✓ Mode — {clean_mode} (this run)")
        lines.append("  ● Handed to Primary — launching team now")
        return "\n".join(lines)

    pre = preflight if isinstance(preflight, Mapping) else {}
    pre_bits: list[str] = []
    if pre.get("has_git"):
        pre_bits.append("git repo")
    if pre.get("has_test_suite"):
        pre_bits.append("tests detected")
    runners = [sanitize_receipt_text(r) for r in (pre.get("runners") or []) if str(r).strip()]
    runners = [r for r in runners if r]
    if runners:
        pre_bits.append("tools: " + ", ".join(runners[:4]))

    lane_list = [sanitize_receipt_text(name).lstrip("@") for name in (lanes or []) if str(name).strip()]
    lane_list = [n for n in lane_list if n]
    lane_names = ", ".join(f"@{name}" for name in lane_list[:6]) or "@coordinator"

    judge_list = [sanitize_receipt_text(name).lstrip("@") for name in (judges or []) if str(name).strip()]
    judge_list = [n for n in judge_list if n]
    judge_names = ", ".join(f"@{name}" for name in judge_list[:3])

    seat_count = int(seats or 0)
    clean_profile = sanitize_receipt_text(profile) or "auto"
    planned = max(0, int(planned_count or 0))

    lines: list[str] = []
    if clean_workflow:
        lines.append(f"  ✓ Workflow — {clean_workflow} (explicit deterministic path)")
    lines.extend(
        [
            "hermes-swarm: swarm launch queued",
            f"  ✓ Goal understood — {goal_text}",
            "  ✓ Preflight — " + (" · ".join(pre_bits) if pre_bits else "ready to run"),
            f"  ✓ Team sized — {clean_profile} ({seat_count} seats) · {len(lane_list)} lane(s)",
        ]
    )
    if clean_topology:
        lines.append(f"  ✓ Topology — {clean_topology} (this run)")
    if clean_mode in ("room", "pyramid"):
        lines.append(f"  ✓ Mode — interaction {clean_mode} (this run)")
    lines.append(
        f"  ✓ Plan — {planned} task(s) queued"
        if planned
        else "  ✓ Plan — @coordinator is splitting the work"
    )
    lines.append(
        f"  ● First turn dispatched — @coordinator is briefing {lane_names}"
        + (f" with {judge_names} judging" if judge_names else "")
    )
    lines.append("  Next: /swarm status shows progress · /swarm-goal <new goal> re-aims it mid-flight")
    return "\n".join(lines)


__all__ = [
    "format_launch_receipt",
    "format_swarm_notice",
    "sanitize_receipt_text",
]
