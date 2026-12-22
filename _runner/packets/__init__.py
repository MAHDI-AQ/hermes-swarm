"""Wave 28.18 — Six dedicated AX v2 seat packet composers + Compaction-Proof Active Seat Capsule.

Six seats:
  ``primary``     — Vision & Planning; steers @coordinator.
  ``coordinator`` — root coordinator (and child-lead sub-swarm compatibility helpers).
  ``lead``        — workstream lead inside a swarm tree.
  ``worker``      — specialist builder/researcher; zero git/pytest jargon in non-code scopes.
  ``helper``      — stateless micro-packet (``< 600`` tokens): toolsmith/briefer/chore/secretary.
  ``judge``       — verifier/critic/breaker/auditor: candidate cwd, base..candidate diff,
                    Test-Tamper Alert, Rubric/Oracle, strict maker-rationale blinding.

Every composer exposes ``SEAT``, ``header(ctx)``, ``guidance(ctx)`` and ``compose(ctx)`` so the
work-packet compiler, the post-compaction hook (28.18B) and focused probes can call them
directly. ``compile_active_seat_capsule`` renders the ``<= 250``-token capsule restored after
context compaction (names ``$SWARM_LEASE_DIR`` and ``COMPASS.md``).
"""

from __future__ import annotations

import contextlib
import re
from typing import Any

from . import coordinator, helper, judge, lead, primary, worker

SEAT_PRIMARY = "primary"
SEAT_COORDINATOR = "coordinator"
SEAT_LEAD = "lead"
SEAT_WORKER = "worker"
SEAT_HELPER = "helper"
SEAT_JUDGE = "judge"

SEAT_COMPOSERS: dict[str, Any] = {
    SEAT_PRIMARY: primary,
    SEAT_COORDINATOR: coordinator,
    SEAT_LEAD: lead,
    SEAT_WORKER: worker,
    SEAT_HELPER: helper,
    SEAT_JUDGE: judge,
}

SEATS: tuple[str, ...] = (
    SEAT_PRIMARY,
    SEAT_COORDINATOR,
    SEAT_LEAD,
    SEAT_WORKER,
    SEAT_HELPER,
    SEAT_JUDGE,
)

for _seat_mod in SEAT_COMPOSERS.values():
    if not hasattr(_seat_mod, "compose_packet"):
        setattr(_seat_mod, "compose_packet", _seat_mod.compose)
    if not hasattr(_seat_mod, "compile_packet"):
        setattr(_seat_mod, "compile_packet", _seat_mod.compose)

ACTIVE_SEAT_CAPSULE_MAX_TOKENS = 250

try:
    from _policies.profiles import (
        COORDINATOR_ROLE_NAMES as _COORDINATOR_ROLE_NAMES,
        HELPER_ROLE_NAMES as _HELPER_ROLE_NAMES,
        JUDGE_ROLE_NAMES as _JUDGE_ROLE_NAMES,
    )
except Exception:
    try:
        from ..._policies.profiles import (  # type: ignore[no-redef]
            COORDINATOR_ROLE_NAMES as _COORDINATOR_ROLE_NAMES,
            HELPER_ROLE_NAMES as _HELPER_ROLE_NAMES,
            JUDGE_ROLE_NAMES as _JUDGE_ROLE_NAMES,
        )
    except Exception:
        _JUDGE_ROLE_NAMES = frozenset(
            {"verifier", "critic", "breaker", "auditor", "security", "warden", "judge", "reviewer"}
        )
        _HELPER_ROLE_NAMES = frozenset(
            {"briefer", "chore", "toolsmith", "secretary", "refinery", "steward", "stewards", "helper"}
        )
        _COORDINATOR_ROLE_NAMES = frozenset({"coordinator", "orchestrator", "manager"})
_LEAD_ROLE_NAMES = frozenset({"lead", "sub-lead", "sublead", "domain-lead", "domain_lead", "supervisor"})
_PRIMARY_ROLE_NAMES = frozenset({"primary", "owner", "user", "human"})


def _norm_role(*values: Any) -> str:
    for value in values:
        text = str(value or "").strip().lower().lstrip("@")
        if text:
            return text
    return ""


def get_composer(seat: str) -> Any:
    """Return the seat composer module (defaults to ``worker`` for unknown seats)."""
    key = str(seat or "").strip().lower()
    return SEAT_COMPOSERS.get(key) or SEAT_COMPOSERS[SEAT_WORKER]


def seat_kind_for(
    role_profile: Any = "",
    role_name: Any = "",
    *,
    is_owner: bool = False,
    has_member: bool = False,
    is_child_lead: bool = False,
    can_judge: bool = False,
    can_manage: bool = False,
    is_non_code: bool = False,
    helper_kind: Any = "",
) -> str:
    """Classify a seat into one of the six composers (``primary|coordinator|lead|worker|helper|judge``)."""
    role = _norm_role(role_profile, role_name)
    name = _norm_role(role_name, role_profile)
    blob = f"{role} {name}".strip()
    if helper_kind:
        return SEAT_HELPER
    if role in _HELPER_ROLE_NAMES or name in _HELPER_ROLE_NAMES or role.startswith("steward") or name.startswith("steward"):
        return SEAT_HELPER
    if can_judge or role in _JUDGE_ROLE_NAMES or name in _JUDGE_ROLE_NAMES:
        return SEAT_JUDGE
    if role in _PRIMARY_ROLE_NAMES and not has_member:
        return SEAT_PRIMARY
    if is_child_lead or role in _LEAD_ROLE_NAMES or name in _LEAD_ROLE_NAMES or "lead" in blob.split():
        return SEAT_LEAD
    if can_manage or role in _COORDINATOR_ROLE_NAMES or name in _COORDINATOR_ROLE_NAMES or "coordinator" in blob:
        return SEAT_COORDINATOR
    if not has_member and is_owner:
        return SEAT_PRIMARY
    return SEAT_WORKER


def compose_seat(seat: str, ctx: dict[str, Any] | None = None, **overrides: Any) -> str:
    """Render a seat packet using its dedicated composer (never raises)."""
    mod = get_composer(seat)
    try:
        return str(mod.compose(ctx, **overrides) or "")
    except Exception as exc:  # pragma: no cover - fail-safe
        c = {**(ctx or {}), **overrides}
        return f"You are @{c.get('lane_key') or seat} ({c.get('role') or seat}). ({exc})"


# ── Compaction-Proof Active Seat Capsule (<= 250 tokens) ─────────────────────
def _flat(value: Any, limit: int = 160) -> str:
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)].rstrip() + "…"


def estimate_tokens(text: Any) -> int:
    s = str(text or "")
    if not s.strip():
        return 0
    return max((len(s) + 3) // 4, len(re.findall(r"\S+", s)))


def _cap_capsule(text: str, max_tokens: int) -> str:
    s = str(text or "").strip()
    if estimate_tokens(s) <= max_tokens:
        return s
    char_cap = max(40, int(max_tokens) * 4)
    out = s[:char_cap]
    words = out.split()
    if len(words) > max_tokens:
        out = " ".join(words[: max(1, max_tokens - 1)])
    if len(out) > char_cap:
        out = out[:char_cap]
    return out.rstrip(" ,;·-") + "…" if not out.endswith("…") else out


def _json_loads(raw: Any, default: Any = None) -> Any:
    import json

    if isinstance(raw, (dict, list)):
        return raw
    if not raw or not isinstance(raw, str):
        return default
    try:
        return json.loads(raw)
    except Exception:
        return default


def _resolve_lease_dir_for_capsule(
    conn: Any,
    scope_id: str,
    step: dict[str, Any] | None,
    member: dict[str, Any] | None,
    packet: dict[str, Any],
    explicit: str,
) -> str:
    if explicit:
        return explicit
    for key in ("brain_lease_dir", "lease_dir", "SWARM_LEASE_DIR", "lease_path"):
        val = str(packet.get(key) or (member or {}).get(key) or "").strip()
        if val:
            return val
    if conn is not None and scope_id and step is not None and step.get("step_id"):
        with contextlib.suppress(Exception):
            pkg = (__package__ or "").rpartition(".")[0]
            mod = None
            for name in (f"{pkg}._brain.shift_ritual" if pkg else "", "hermes_swarm._brain.shift_ritual", "plugin._brain.shift_ritual"):
                if not name:
                    continue
                with contextlib.suppress(Exception):
                    import importlib

                    mod = importlib.import_module(name)
                    break
            if mod is not None:
                fn = getattr(mod, "resolve_lease_dir", None)
                if callable(fn):
                    val = fn(
                        step_pkt=packet,
                        scope_id=scope_id,
                        step_id=int(step.get("step_id") or 0),
                        role=str(step.get("role_profile") or packet.get("role_profile") or "worker"),
                    )
                    if val:
                        return str(val)
    return ""


def compile_active_seat_capsule(
    conn: Any = None,
    scope_id: str = "",
    session_id: Any = "",
    *,
    step: dict[str, Any] | None = None,
    step_id: int = 0,
    member: dict[str, Any] | None = None,
    scope: dict[str, Any] | None = None,
    lease_dir: str = "",
    project_root: str = "",
    seat: str = "",
    role_profile: str = "",
    role_name: str = "",
    lane_key: str = "",
    objective: str = "",
    goal: str = "",
    workstream: str = "",
    allowed_paths: list[Any] | None = None,
    checklist: list[dict[str, Any]] | None = None,
    next_action: str = "",
    max_tokens: int = ACTIVE_SEAT_CAPSULE_MAX_TOKENS,
    **_: Any,
) -> str:
    """Render the ``<= 250``-token Compaction-Proof Active Seat Capsule (restored on post_compaction).

    Always names ``$SWARM_LEASE_DIR`` and ``COMPASS.md`` so a compacted worker knows exactly where
    its objective/scope checklist lives; the capsule is derived live from the bus/desk files and
    never from chat history.
    """
    # Tolerate a positional step dict / step id in the third slot.
    if isinstance(session_id, dict) and step is None:
        step = session_id
        session_id = ""
    elif isinstance(session_id, int) and not isinstance(session_id, bool) and not step_id:
        step_id = int(session_id)
        session_id = ""
    session_id = str(session_id or "")
    step_row = dict(step) if isinstance(step, dict) else None
    if step_row is None and conn is not None and scope_id and int(step_id or 0) > 0:
        with contextlib.suppress(Exception):
            row_s = conn.execute(
                "SELECT * FROM steps WHERE scope_id = ? AND step_id = ?",
                (scope_id, int(step_id)),
            ).fetchone()
            step_row = dict(row_s) if row_s is not None else None
    member_row = dict(member) if isinstance(member, dict) else None
    scope_row = dict(scope) if isinstance(scope, dict) else None
    packet: dict[str, Any] = {}
    role_prof = str(role_profile or "")
    if conn is not None and scope_id:
        with contextlib.suppress(Exception):
            if scope_row is None:
                scope_row = dict(conn_scope_get(conn, scope_id) or {})
            if member_row is None and session_id:
                member_row = _call_member_row(conn, scope_id, session_id)
            if step_row is None and session_id:
                with contextlib.suppress(Exception):
                    row = conn.execute(
                        "SELECT * FROM steps WHERE scope_id = ? AND child_session = ? "
                        "ORDER BY CASE status WHEN 'active' THEN 0 WHEN 'waiting' THEN 1 WHEN 'pending' THEN 2 ELSE 3 END, step_id DESC LIMIT 1",
                        (scope_id, session_id),
                    ).fetchone()
                    step_row = dict(row) if row is not None else None
    if step_row is not None:
        packet = _json_loads(step_row.get("work_packet_json"), {}) or {}
        if not isinstance(packet, dict):
            packet = {}
    scope_row = scope_row or {}
    member_row = member_row or {}
    vision = _json_loads(scope_row.get("vision_anchor_json"), {}) or {}

    lane = (
        str(lane_key or "").strip()
        or str((step_row or {}).get("lane_key") or (step_row or {}).get("name") or "").strip()
        or str(member_row.get("role_name") or "").strip()
        or str(packet.get("lane_key") or "").strip()
    )
    role = (
        str(role_prof or "").strip()
        or str((step_row or {}).get("role_profile") or "").strip()
        or str(member_row.get("role_profile") or "").strip()
        or str(packet.get("role") or packet.get("role_profile") or "").strip()
        or "worker"
    )
    from_role = role.lower()
    kind = str(seat or "").strip().lower() or seat_kind_for(
        from_role,
        lane,
        is_owner=bool(session_id and session_id == str(scope_row.get("owner_session") or "")) and not member_row,
        has_member=bool(member_row),
        can_judge=from_role in _JUDGE_ROLE_NAMES,
        can_manage=from_role in _COORDINATOR_ROLE_NAMES or from_role in _LEAD_ROLE_NAMES,
        helper_kind=packet.get("helper") or "",
    )
    if not scope_id:
        scope_id = str((packet.get("scope_id") or scope_row.get("scope_id") or "")).strip()
    goal_txt = str(goal or vision.get("goal") or vision.get("objective") or "").strip()
    objective_txt = str(
        objective
        or packet.get("objective")
        or packet.get("brief")
        or (step_row or {}).get("name")
        or ""
    ).strip()
    workstream_txt = str(workstream or packet.get("workstream") or "").strip()
    lease = _resolve_lease_dir_for_capsule(conn, scope_id, step_row, member_row, packet, str(lease_dir or "").strip())
    paths = list(allowed_paths or packet.get("allowed_paths") or [])
    if not paths and packet.get("review_paths"):
        paths = list(packet.get("review_paths") or [])
    paths_txt = ", ".join(str(p) for p in paths[:6] if str(p or "").strip())
    next_txt = str(
        next_action
        or packet.get("next_action")
        or (
            "finish with one compound hive_submit(outcome='done', summary=..., artifacts=[...], facts=[...], checklist_completed=[...], handoff={...})."
            if kind in (SEAT_WORKER, SEAT_HELPER)
            else "continue the active lane and keep the board updated."
        )
    ).strip()

    label = {
        SEAT_PRIMARY: "Primary",
        SEAT_COORDINATOR: "@coordinator",
        SEAT_LEAD: "@lead",
        SEAT_WORKER: "Worker",
        SEAT_HELPER: "Helper",
        SEAT_JUDGE: "Judge",
    }.get(kind, "Worker")

    lease_line = (
        f"Lease: $SWARM_LEASE_DIR={lease} · read COMPASS.md + CHECKLIST.json"
        if lease
        else "Lease: $SWARM_LEASE_DIR (unset) · read COMPASS.md when your lease is created"
    )

    def _render(*, include_goal: bool = True, include_next: bool = True, include_paths: bool = True, wo_limit: int = 150) -> str:
        lines = [f"[ACTIVE SEAT CAPSULE] {label} · @{lane or kind}" + (f" · scope {scope_id}" if scope_id else "")]
        if include_goal and goal_txt:
            lines.append(f"Goal: {_flat(goal_txt, 110)}")
        if objective_txt:
            lines.append(f"Assignment: {_flat(objective_txt, wo_limit)}")
        if workstream_txt:
            lines.append(f"Workstream: {_flat(workstream_txt, 60)}")
        if include_paths and paths_txt:
            lines.append(f"Scope paths: {_flat(paths_txt, 120)}")
        lines.append(lease_line)
        items = checklist or []
        if isinstance(items, list) and items:
            done_n = sum(1 for it in items if isinstance(it, dict) and it.get("done"))
            first_open = next(
                (str(it.get("item") or "").strip() for it in items if isinstance(it, dict) and not it.get("done")),
                "",
            )
            cl = f"Checklist: {done_n}/{len(items)} done"
            if first_open:
                cl += f" · next: {_flat(first_open, 70)}"
            lines.append(cl)
        if include_next and next_txt:
            lines.append(f"Next: {_flat(next_txt, 150)}")
        return "\n".join(line for line in lines if str(line).strip())

    budget = max(80, int(max_tokens or ACTIVE_SEAT_CAPSULE_MAX_TOKENS))
    text = _render()
    if estimate_tokens(text) <= budget:
        return text
    # Trim in a deterministic order while preserving the lease/COMPASS line.
    for include_goal, include_paths, include_next, wo_limit in (
        (False, True, True, 150),
        (False, True, True, 90),
        (False, False, True, 70),
        (False, False, False, 60),
    ):
        text = _render(
            include_goal=include_goal,
            include_paths=include_paths,
            include_next=include_next,
            wo_limit=wo_limit,
        )
        if estimate_tokens(text) <= budget:
            return text
    return _cap_capsule(text, budget)


# Small indirection seams so the capsule can resolve the bus without importing it eagerly.
def _bus_module() -> Any:
    import importlib
    import sys

    pkg = (__package__ or "").rpartition(".")[0]
    names = [f"{pkg}.bus" if pkg else "", "hermes_swarm.bus", "plugin.bus", "bus"]
    for name in names:
        if not name:
            continue
        mod = sys.modules.get(name)
        if mod is not None and callable(getattr(mod, "scope_get", None)):
            return mod
    for name in names:
        if not name:
            continue
        with contextlib.suppress(Exception):
            mod = importlib.import_module(name)
            if callable(getattr(mod, "scope_get", None)):
                return mod
    return None


def conn_scope_get(conn: Any, scope_id: str) -> dict[str, Any] | None:
    bus = _bus_module()
    if bus is not None:
        with contextlib.suppress(Exception):
            return bus.scope_get(conn, scope_id)
    with contextlib.suppress(Exception):
        row = conn.execute("SELECT * FROM scopes WHERE scope_id = ?", (scope_id,)).fetchone()
        return dict(row) if row is not None else None
    return None


def _call_member_row(conn: Any, scope_id: str, session_id: str) -> dict[str, Any] | None:
    bus = _bus_module()
    if bus is None:
        return None
    with contextlib.suppress(Exception):
        res = bus.member_row(conn, scope_id, session_id)
        if isinstance(res, dict):
            return res
    return None


# Aliases used by hooks/tests in 28.18B.
compile_seat_capsule = compile_active_seat_capsule
build_active_seat_capsule = compile_active_seat_capsule
active_seat_capsule = compile_active_seat_capsule


__all__ = [
    "ACTIVE_SEAT_CAPSULE_MAX_TOKENS",
    "SEATS",
    "SEAT_COMPOSERS",
    "SEAT_PRIMARY",
    "SEAT_COORDINATOR",
    "SEAT_LEAD",
    "SEAT_WORKER",
    "SEAT_HELPER",
    "SEAT_JUDGE",
    "active_seat_capsule",
    "build_active_seat_capsule",
    "compile_active_seat_capsule",
    "compile_seat_capsule",
    "compose_seat",
    "estimate_tokens",
    "get_composer",
    "seat_kind_for",
]
