"""Wave 28.18 — Helper agent packet composer (stateless ``< 600``-token micro-packet)."""

from __future__ import annotations

import re
from typing import Any

SEAT = "helper"
MAX_HELPER_PACKET_TOKENS = 600


def _s(value: Any, limit: int = 4000) -> str:
    text = str(value or "").strip()
    return text[:limit] if limit else text


def estimate_tokens(text: Any) -> int:
    s = str(text or "")
    if not s.strip():
        return 0
    return max((len(s) + 3) // 4, len(re.findall(r"\S+", s)))


def cap_tokens(text: Any, max_tokens: int = MAX_HELPER_PACKET_TOKENS) -> str:
    s = str(text or "").strip()
    if estimate_tokens(s) <= max_tokens:
        return s
    char_cap = max(32, int(max_tokens) * 4)
    out = s[:char_cap]
    words = out.split()
    if len(words) > max_tokens:
        out = " ".join(words[: max(1, max_tokens - 1)])
    if len(out) > char_cap:
        out = out[:char_cap]
    if out.endswith("…"):
        return out
    return out.rstrip(" ,;·-") + "…"


def header(ctx: dict[str, Any] | None = None, **_: Any) -> str:
    c = dict(ctx or {})
    lane = _s(c.get("lane_key")) or _s(c.get("role")) or "helper"
    role = _s(c.get("role")) or "helper"
    return f"You are @{lane} (stateless helper, {role})."


def guidance(ctx: dict[str, Any] | None = None, **overrides: Any) -> str:
    c = {**(ctx or {}), **overrides}
    label = _s(c.get("helper_label")) or _s(c.get("role")) or "helper"
    can_write = bool(c.get("can_write", False))
    shape_hint = "Shapes: facts=[{key, value, kind?}], artifacts=[{name, kind, text}] (or existing file path)."
    if not can_write:
        lines = [
            "Read-only helper: do not modify files; return findings through hive_submit.",
            "Finish in one call: hive_submit(outcome='done'|'blocked', summary=..., artifacts=[...], facts=[...]).",
            shape_hint,
            f"Helper kind: {label} · stateless (no lease, no folder of your own).",
            "Read shared facts first with hive_memory(action='query'); ask via hive_post(to='@coordinator', message=...).",
        ]
    else:
        lines = [
            f"Helper kind: {label} · stateless (no lease directory of your own).",
            "Finish in one call: hive_submit(outcome='done'|'blocked', summary=..., files=[...], artifacts=[...], facts=[...]).",
            shape_hint,
            "Read shared facts first with hive_memory(action='query'); ask via hive_post(to='@coordinator', message=...).",
        ]
    return "\n".join(lines)


def compose(ctx: dict[str, Any] | None = None, **overrides: Any) -> str:
    """Render a compact ``< 600``-token Helper micro-packet."""
    c = {**(ctx or {}), **overrides}
    parts: list[str] = [header(c)]
    objective = _s(c.get("objective") or c.get("brief"))
    if objective:
        parts.append(f"Task:\n{objective}")
    paths = [str(p) for p in (c.get("allowed_paths") or []) if str(p).strip()]
    if paths:
        parts.append(f"Paths: {', '.join(paths[:8])}")
    workstream = _s(c.get("workstream"))
    if workstream:
        parts.append(f"Workstream: {workstream}")
    scope_id = _s(c.get("scope_id"))
    if scope_id:
        parts.append(f"Scope: {scope_id}")
    facts = c.get("facts") or []
    if isinstance(facts, list) and facts:
        parts.append("Facts: " + " | ".join(str(f)[:120] for f in facts[:3]))
    parts.append(guidance(c))
    return cap_tokens("\n\n".join(p for p in parts if p), MAX_HELPER_PACKET_TOKENS)


__all__ = [
    "SEAT",
    "MAX_HELPER_PACKET_TOKENS",
    "cap_tokens",
    "compose",
    "estimate_tokens",
    "guidance",
    "header",
]
