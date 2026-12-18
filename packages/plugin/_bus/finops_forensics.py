"""Wave 29.0 per-seat FinOps forensics profiler.

Persists additive per-session / per-role token, tool, latency and cost attribution inside the
scope's existing ``runtime_kv`` ``scope_metrics`` JSON blob (under ``forensics``), so the SQLite
schema (``SCHEMA_VERSION = 12``) is never touched and every existing reader keeps working.

Attribution model (all fields additive, fail-safe):
  * tokens: ``tokens_in``, ``tokens_out``, ``cache_read``, ``cache_write``, ``reasoning_tokens``;
  * time: ``wall_active_s`` (measured in-turn execution) vs. ``resumption_idle_gap_s`` (dead time
    between the latest seat finishing and the next seat/orchestrator waking);
  * tools: ``domain_tool_calls`` (everything not prefixed ``hive_``) vs. ``protocol_tool_calls``
    (``hive_*`` itemized per tool name) plus ``protocol_rejections_count``;
  * overhead: ``orchestration_overhead_ratio =
    (orchestrator_seat_tokens + protocol_turn_tokens) / max(1, total_scope_tokens)``
    where ``orchestrator_seat_tokens`` is every token billed to an orchestrator seat and
    ``protocol_turn_tokens`` is every token of a non-orchestrator turn whose only tool calls were
    protocol (``hive_*``) calls.  The two terms are disjoint by construction;
  * cost: ``reported_cost_usd`` and ``estimated_api_equiv_usd`` are accumulated separately and
    are never conflated.
"""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Iterable, Mapping
from typing import Any

from ._ref import bus_ref as _b

FINOPS_VERSION = 1
FINOPS_FIELD = "forensics"
FINOPS_SCOPE_METRICS_KV = "scope_metrics"

FINOPS_COUNTER_KEYS: tuple[str, ...] = (
    "tokens_in",
    "tokens_out",
    "cache_read",
    "cache_write",
    "reasoning_tokens",
    "orchestrator_seat_tokens",
    "protocol_turn_tokens",
    "wall_active_s",
    "resumption_idle_gap_s",
    "domain_tool_calls",
    "protocol_tool_calls",
    "protocol_rejections_count",
    "reported_cost_usd",
    "estimated_api_equiv_usd",
)

_FINOPS_INT_KEYS: frozenset[str] = frozenset(
    {
        "tokens_in",
        "tokens_out",
        "cache_read",
        "cache_write",
        "reasoning_tokens",
        "orchestrator_seat_tokens",
        "protocol_turn_tokens",
        "domain_tool_calls",
        "protocol_tool_calls",
        "protocol_rejections_count",
    }
)

_ORCHESTRATOR_ROLE_HINTS: frozenset[str] = frozenset(
    {"primary", "owner", "coordinator", "orchestrator", "lead", "manager", "parent", "sub-coordinator"}
)

_FINOPS_TURN_LOCK = threading.Lock()
_FINOPS_TURN_TOOLS: dict[tuple[str, str], dict[str, int]] = {}

# Wave 29.0: hook-side per-scope pending attribution ops. Tool/API hooks enqueue here so
# read-only turns never open a BEGIN IMMEDIATE transaction; the coalesced budget flusher
# drains and applies them inside its single batched transaction. Reports overlay pending
# ops so readers see a consistent view before the flush lands.
_FINOPS_PENDING_LOCK = threading.Lock()
_FINOPS_PENDING_OPS: dict[str, list[dict[str, Any]]] = {}
_FINOPS_PENDING_MAX = 4096


def _ff_tokens_total(counters: Mapping[str, Any]) -> int:
    return (
        int(counters.get("tokens_in") or 0)
        + int(counters.get("tokens_out") or 0)
        + int(counters.get("cache_read") or 0)
        + int(counters.get("cache_write") or 0)
    )


def _ff_overhead_ratio(totals: Mapping[str, Any]) -> float:
    total = _ff_tokens_total(totals)
    overhead = int(totals.get("orchestrator_seat_tokens") or 0) + int(totals.get("protocol_turn_tokens") or 0)
    return round(overhead / max(1, total), 6)


def finops_empty_counters() -> dict[str, Any]:
    """Fresh zeroed counter bucket (one seat, one role or the scope totals)."""
    out: dict[str, Any] = {k: (0 if k in _FINOPS_INT_KEYS else 0.0) for k in FINOPS_COUNTER_KEYS}
    out["total_tokens"] = 0
    out["orchestration_overhead_ratio"] = 0.0
    return out


def finops_is_protocol_tool(tool_name: Any) -> bool:
    """True for the swarm protocol surface (``hive_*``); every other tool is a domain call."""
    return str(tool_name or "").strip().lower().startswith("hive_")


def finops_is_orchestrator(role: Any = "", role_profile: Any = "") -> bool:
    """True when this seat is an orchestrator/coordinator/primary seat."""
    profile = str(role_profile or "").strip().lower().lstrip("@")
    name = str(role or "").strip().lower().lstrip("@")
    if profile and profile in _ORCHESTRATOR_ROLE_HINTS:
        return True
    if name and (name in _ORCHESTRATOR_ROLE_HINTS or "coordinator" in name or "orchestrator" in name):
        return True
    if profile and ("coordinator" in profile or "orchestrator" in profile):
        return True
    return False


def _ff_seat(store: dict[str, Any], session_id: str, *, role: str = "", role_profile: str = "",
             is_orchestrator: bool | None = None) -> dict[str, Any]:
    sid = str(session_id or "").strip() or "unknown"
    sessions = store.get("by_session")
    if not isinstance(sessions, dict):
        sessions = {}
        store["by_session"] = sessions
    seat = sessions.get(sid)
    if not isinstance(seat, dict):
        seat = {
            "session_id": sid,
            "role": str(role or ""),
            "role_profile": str(role_profile or ""),
            "is_orchestrator": bool(is_orchestrator),
            "counters": finops_empty_counters(),
            "protocol_tools": {},
            "domain_tools": {},
        }
        sessions[sid] = seat
    if role:
        seat["role"] = str(role)
    if role_profile:
        seat["role_profile"] = str(role_profile)
    if is_orchestrator is not None:
        seat["is_orchestrator"] = bool(is_orchestrator)
    if not isinstance(seat.get("counters"), dict):
        seat["counters"] = finops_empty_counters()
    for k in FINOPS_COUNTER_KEYS:
        seat["counters"].setdefault(k, 0 if k in _FINOPS_INT_KEYS else 0.0)
    if not isinstance(seat.get("protocol_tools"), dict):
        seat["protocol_tools"] = {}
    if not isinstance(seat.get("domain_tools"), dict):
        seat["domain_tools"] = {}
    return seat


def _ff_role_key(role: str, role_profile: str) -> str:
    return str(role_profile or role or "unknown").strip().lower() or "unknown"


def _ff_role(store: dict[str, Any], role: str, role_profile: str) -> dict[str, Any]:
    key = _ff_role_key(role, role_profile)
    roles = store.get("by_role")
    if not isinstance(roles, dict):
        roles = {}
        store["by_role"] = roles
    rec = roles.get(key)
    if not isinstance(rec, dict):
        rec = {
            "role": key,
            "role_profiles": [],
            "counters": finops_empty_counters(),
            "protocol_tools": {},
            "domain_tools": {},
        }
        roles[key] = rec
    if not isinstance(rec.get("counters"), dict):
        rec["counters"] = finops_empty_counters()
    for k in FINOPS_COUNTER_KEYS:
        rec["counters"].setdefault(k, 0 if k in _FINOPS_INT_KEYS else 0.0)
    if not isinstance(rec.get("protocol_tools"), dict):
        rec["protocol_tools"] = {}
    if not isinstance(rec.get("domain_tools"), dict):
        rec["domain_tools"] = {}
    prof = str(role_profile or "").strip().lower()
    if prof:
        profs = rec.get("role_profiles")
        if not isinstance(profs, list):
            profs = []
            rec["role_profiles"] = profs
        if prof not in profs:
            profs.append(prof)
    return rec


def _ff_empty_store() -> dict[str, Any]:
    return {
        "v": FINOPS_VERSION,
        "updated_ts": 0.0,
        "totals": {k: (0 if k in _FINOPS_INT_KEYS else 0.0) for k in FINOPS_COUNTER_KEYS},
        "by_session": {},
        "by_role": {},
        "protocol_tools": {},
        "domain_tools": {},
    }


def _ff_bump(counters: dict[str, Any], key: str, delta: Any) -> None:
    if key in _FINOPS_INT_KEYS:
        counters[key] = int(counters.get(key) or 0) + max(0, int(delta or 0))
    else:
        counters[key] = round(float(counters.get(key) or 0.0) + max(0.0, float(delta or 0.0)), 6)


def _ff_finalize_store(store: dict[str, Any]) -> None:
    totals = store.setdefault("totals", {})
    for k in FINOPS_COUNTER_KEYS:
        totals.setdefault(k, 0 if k in _FINOPS_INT_KEYS else 0.0)
    totals["total_tokens"] = _ff_tokens_total(totals)
    totals["orchestration_overhead_ratio"] = _ff_overhead_ratio(totals)
    for key, bucket in (("by_session", "counters"), ("by_role", "counters")):
        group = store.get(key)
        if not isinstance(group, dict):
            continue
        for rec in group.values():
            if not isinstance(rec, dict):
                continue
            c = rec.get(bucket)
            if not isinstance(c, dict):
                c = finops_empty_counters()
                rec[bucket] = c
            c["total_tokens"] = _ff_tokens_total(c)
            c["orchestration_overhead_ratio"] = _ff_overhead_ratio(c)


def _ff_ensure_store(raw: Any) -> dict[str, Any]:
    store = dict(raw) if isinstance(raw, Mapping) else {}
    base = _ff_empty_store()
    for k in ("by_session", "by_role", "protocol_tools", "domain_tools"):
        if not isinstance(store.get(k), dict):
            store[k] = base[k]
    totals = store.get("totals")
    if not isinstance(totals, dict):
        totals = {}
    for k in FINOPS_COUNTER_KEYS:
        totals.setdefault(k, 0 if k in _FINOPS_INT_KEYS else 0.0)
    store["totals"] = totals
    store["v"] = int(store.get("v") or FINOPS_VERSION)
    _ff_finalize_store(store)
    return store


def _ff_report_from_store(scope_id: str, raw: Any) -> dict[str, Any]:
    store = _ff_ensure_store(raw)
    totals = dict(store["totals"])
    seats: list[dict[str, Any]] = []
    by_session: dict[str, Any] = {}
    for sid, seat in (store.get("by_session") or {}).items():
        if not isinstance(seat, dict):
            continue
        counters = dict(seat.get("counters") or {})
        counters["total_tokens"] = _ff_tokens_total(counters)
        counters["orchestration_overhead_ratio"] = _ff_overhead_ratio(counters)
        row = {
            "session_id": str(seat.get("session_id") or sid),
            "role": str(seat.get("role") or ""),
            "role_profile": str(seat.get("role_profile") or ""),
            "is_orchestrator": bool(seat.get("is_orchestrator")),
            **counters,
            "protocol_tools": dict(seat.get("protocol_tools") or {}),
            "domain_tools": dict(seat.get("domain_tools") or {}),
        }
        by_session[str(sid)] = row
        seats.append(row)
    seats.sort(key=lambda r: (-int(r.get("total_tokens") or 0), str(r.get("session_id") or "")))
    by_role: dict[str, Any] = {}
    for rk, rec in (store.get("by_role") or {}).items():
        if not isinstance(rec, dict):
            continue
        counters = dict(rec.get("counters") or {})
        counters["total_tokens"] = _ff_tokens_total(counters)
        counters["orchestration_overhead_ratio"] = _ff_overhead_ratio(counters)
        by_role[str(rk)] = {
            "role": str(rec.get("role") or rk),
            "role_profiles": list(rec.get("role_profiles") or []),
            **counters,
            "protocol_tools": dict(rec.get("protocol_tools") or {}),
            "domain_tools": dict(rec.get("domain_tools") or {}),
        }
    out = finops_empty_report(scope_id)
    out.update(
        {
            "found": True,
            "version": int(store.get("v") or FINOPS_VERSION),
            "updated_ts": float(store.get("updated_ts") or 0.0),
            "totals": totals,
            "by_session": by_session,
            "by_role": by_role,
            "seats": seats,
            "protocol_tools": dict(store.get("protocol_tools") or {}),
            "domain_tools": dict(store.get("domain_tools") or {}),
        }
    )
    return out


def finops_empty_report(scope_id: str = "") -> dict[str, Any]:
    """Zeroed, schema-stable forensics report for a scope with no recorded attribution yet."""
    return {
        "ok": True,
        "scope_id": str(scope_id or "").strip(),
        "found": False,
        "version": FINOPS_VERSION,
        "updated_ts": 0.0,
        "totals": finops_empty_counters(),
        "by_session": {},
        "by_role": {},
        "seats": [],
        "protocol_tools": {},
        "domain_tools": {},
    }


def finops_scope_report(conn: Any, scope_id: str) -> dict[str, Any]:
    """Read this scope's forensics report from ``scope_metrics`` (never raises)."""
    sid = str(scope_id or "").strip()
    out = finops_empty_report(sid)
    if conn is None or not sid:
        return out
    try:
        kv = _b.runtime_kv_get(conn, sid, FINOPS_SCOPE_METRICS_KV, default={}) or {}
        fx = kv.get(FINOPS_FIELD) if isinstance(kv, Mapping) else None
        pending = _ff_peek_pending(sid)
        if isinstance(fx, Mapping) or pending:
            store = _ff_ensure_store(fx if isinstance(fx, Mapping) else None)
            _ff_apply_ops(store, pending)
            _ff_finalize_store(store)
            report = _ff_report_from_store(sid, store)
            report["ok"] = True
            return report
    except Exception:
        pass
    return out


def finops_merge_reports(reports: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Merge per-scope forensics reports into one room-level report (additive, deterministic)."""
    merged = finops_empty_report("")
    totals: dict[str, Any] = {k: (0 if k in _FINOPS_INT_KEYS else 0.0) for k in FINOPS_COUNTER_KEYS}
    by_role: dict[str, Any] = {}
    by_scope: dict[str, Any] = {}
    protocol_tools: dict[str, int] = {}
    domain_tools: dict[str, int] = {}
    seats: list[dict[str, Any]] = []
    for rep in reports or ():
        if not isinstance(rep, Mapping):
            continue
        sid = str(rep.get("scope_id") or "")
        if not sid or not rep.get("found"):
            continue
        by_scope[sid] = {
            "totals": dict(rep.get("totals") or {}),
            "seats": list(rep.get("seats") or []),
        }
        rt = rep.get("totals") if isinstance(rep.get("totals"), Mapping) else {}
        for k in FINOPS_COUNTER_KEYS:
            _ff_bump(totals, k, rt.get(k))
        for name, cnt in (rep.get("protocol_tools") or {}).items():
            protocol_tools[name] = int(protocol_tools.get(name) or 0) + int(cnt or 0)
        for name, cnt in (rep.get("domain_tools") or {}).items():
            domain_tools[name] = int(domain_tools.get(name) or 0) + int(cnt or 0)
        for rk, rec in (rep.get("by_role") or {}).items():
            if not isinstance(rec, Mapping):
                continue
            dst = by_role.get(rk)
            if not isinstance(dst, dict):
                dst = {"role": str(rec.get("role") or rk), "role_profiles": list(rec.get("role_profiles") or []),
                       **finops_empty_counters(), "protocol_tools": {}, "domain_tools": {}}
                by_role[rk] = dst
            for k in FINOPS_COUNTER_KEYS:
                _ff_bump(dst, k, rec.get(k))
            pt = rec.get("protocol_tools") if isinstance(rec.get("protocol_tools"), Mapping) else {}
            dt = rec.get("domain_tools") if isinstance(rec.get("domain_tools"), Mapping) else {}
            for name, cnt in pt.items():
                dst["protocol_tools"][name] = int(dst["protocol_tools"].get(name) or 0) + int(cnt or 0)
            for name, cnt in dt.items():
                dst["domain_tools"][name] = int(dst["domain_tools"].get(name) or 0) + int(cnt or 0)
        for seat in rep.get("seats") or []:
            if not isinstance(seat, Mapping):
                continue
            row = dict(seat)
            if sid:
                row["scope_id"] = sid
            seats.append(row)
    totals["total_tokens"] = _ff_tokens_total(totals)
    totals["orchestration_overhead_ratio"] = _ff_overhead_ratio(totals)
    for rec in by_role.values():
        rec["total_tokens"] = _ff_tokens_total(rec)
        rec["orchestration_overhead_ratio"] = _ff_overhead_ratio(rec)
    seats.sort(key=lambda r: (-int(r.get("total_tokens") or 0), str(r.get("session_id") or "")))
    merged.update(
        {
            "found": bool(by_scope),
            "totals": totals,
            "by_scope": by_scope,
            "by_role": by_role,
            "seats": seats,
            "protocol_tools": protocol_tools,
            "domain_tools": domain_tools,
        }
    )
    return merged


def _ff_mutate(conn: Any, scope_id: str, mutate: Any) -> dict[str, Any]:
    sid = str(scope_id or "").strip()
    if conn is None or not sid:
        return {"ok": False, "error": "scope_id_required"}
    if not callable(mutate):
        return {"ok": False, "error": "mutate_required"}

    def _op() -> dict[str, Any]:
        kv_raw = _b.runtime_kv_get(conn, sid, FINOPS_SCOPE_METRICS_KV, default={}) or {}
        kv: dict[str, Any] = dict(kv_raw) if isinstance(kv_raw, Mapping) else {}
        store = _ff_ensure_store(kv.get(FINOPS_FIELD))
        mutate(store)
        now = _b._now()
        store["updated_ts"] = float(now)
        _ff_finalize_store(store)
        new_kv = dict(kv)
        new_kv[FINOPS_FIELD] = store
        new_kv["updated_ts"] = float(now)
        _b.runtime_kv_set(conn, sid, FINOPS_SCOPE_METRICS_KV, new_kv)
        return {"ok": True, "scope_id": sid, "report": _ff_report_from_store(sid, store)}

    try:
        return _b._run_immediate(conn, _op)
    except Exception as exc:  # a profiler must never break the turn it measures
        return {"ok": False, "error": f"forensics_write_failed: {type(exc).__name__}"}


def _ff_apply_op(store: dict[str, Any], op: Mapping[str, Any]) -> None:
    """Apply one queued/direct FinOps mutation to ``store`` (no DB access)."""
    kind = str(op.get("kind") or "")
    if kind == "tool":
        name = str(op.get("name") or "")
        seat_id = str(op.get("seat_id") or "unknown")
        protocol = bool(op.get("protocol"))
        rejected = bool(op.get("rejected"))
        orch = bool(op.get("orch"))
        role = str(op.get("role") or "")
        role_profile = str(op.get("role_profile") or "")
        totals = store["totals"]
        _ff_bump(totals, "protocol_tool_calls" if protocol else "domain_tool_calls", 1)
        if protocol and rejected:
            _ff_bump(totals, "protocol_rejections_count", 1)
        tool_map = store["protocol_tools"] if protocol else store["domain_tools"]
        tool_map[name] = int(tool_map.get(name) or 0) + 1
        seat = _ff_seat(store, seat_id, role=role, role_profile=role_profile, is_orchestrator=orch)
        _ff_bump(seat["counters"], "protocol_tool_calls" if protocol else "domain_tool_calls", 1)
        if protocol and rejected:
            _ff_bump(seat["counters"], "protocol_rejections_count", 1)
        smap = seat["protocol_tools"] if protocol else seat["domain_tools"]
        smap[name] = int(smap.get(name) or 0) + 1
        rrec = _ff_role(store, role, role_profile)
        _ff_bump(rrec["counters"], "protocol_tool_calls" if protocol else "domain_tool_calls", 1)
        if protocol and rejected:
            _ff_bump(rrec["counters"], "protocol_rejections_count", 1)
        rmap = rrec["protocol_tools"] if protocol else rrec["domain_tools"]
        rmap[name] = int(rmap.get(name) or 0) + 1
    elif kind == "usage":
        seat_id = str(op.get("seat_id") or "unknown")
        orch = bool(op.get("orch"))
        proto_only = bool(op.get("proto_only"))
        role = str(op.get("role") or "")
        role_profile = str(op.get("role_profile") or "")
        tokens_in = op.get("tokens_in") or 0
        tokens_out = op.get("tokens_out") or 0
        cache_read = op.get("cache_read") or 0
        cache_write = op.get("cache_write") or 0
        reported = op.get("reported_cost_usd")
        estimated = op.get("estimated_api_equiv_usd")
        seat_tokens = (
            max(0, int(tokens_in))
            + max(0, int(tokens_out))
            + max(0, int(cache_read))
            + max(0, int(cache_write))
        )

        def _apply(counters: dict[str, Any]) -> None:
            _ff_bump(counters, "tokens_in", tokens_in)
            _ff_bump(counters, "tokens_out", tokens_out)
            _ff_bump(counters, "cache_read", cache_read)
            _ff_bump(counters, "cache_write", cache_write)
            _ff_bump(counters, "reasoning_tokens", op.get("reasoning_tokens") or 0)
            _ff_bump(counters, "wall_active_s", op.get("wall_active_s") or 0.0)
            if reported is not None:
                _ff_bump(counters, "reported_cost_usd", reported)
            if estimated is not None:
                _ff_bump(counters, "estimated_api_equiv_usd", estimated)
            if orch:
                _ff_bump(counters, "orchestrator_seat_tokens", seat_tokens)
            elif proto_only:
                _ff_bump(counters, "protocol_turn_tokens", seat_tokens)

        _apply(store["totals"])
        seat = _ff_seat(store, seat_id, role=role, role_profile=role_profile, is_orchestrator=orch)
        _apply(seat["counters"])
        rrec = _ff_role(store, role, role_profile)
        _apply(rrec["counters"])


def _ff_apply_ops(store: dict[str, Any], ops: Iterable[Mapping[str, Any]]) -> None:
    for op in ops or ():
        if isinstance(op, Mapping):
            _ff_apply_op(store, op)


def _ff_peek_pending(scope_id: str) -> list[dict[str, Any]]:
    sid = str(scope_id or "").strip()
    if not sid:
        return []
    with _FINOPS_PENDING_LOCK:
        return list(_FINOPS_PENDING_OPS.get(sid) or ())


def _ff_queue_pending(scope_id: str, op: dict[str, Any]) -> None:
    sid = str(scope_id or "").strip()
    if not sid:
        return
    with _FINOPS_PENDING_LOCK:
        q = _FINOPS_PENDING_OPS.setdefault(sid, [])
        if len(q) < _FINOPS_PENDING_MAX:
            q.append(op)
        while len(_FINOPS_PENDING_OPS) > 2048:
            _FINOPS_PENDING_OPS.pop(next(iter(_FINOPS_PENDING_OPS)))


def finops_drain_pending(scope_id: str) -> list[dict[str, Any]]:
    """Pop all queued attribution ops for ``scope_id`` (called by the coalesced flusher)."""
    sid = str(scope_id or "").strip()
    if not sid:
        return []
    with _FINOPS_PENDING_LOCK:
        return list(_FINOPS_PENDING_OPS.pop(sid, []))


def finops_restore_pending(scope_id: str, ops: Iterable[Mapping[str, Any]]) -> None:
    """Restore drained ops if a flush failed, preserving their original order."""
    sid = str(scope_id or "").strip()
    restored = [dict(op) for op in ops or () if isinstance(op, Mapping)]
    if not sid or not restored:
        return
    with _FINOPS_PENDING_LOCK:
        existing = list(_FINOPS_PENDING_OPS.get(sid) or ())
        _FINOPS_PENDING_OPS[sid] = (restored + existing)[:_FINOPS_PENDING_MAX]


def finops_apply_ops_in_tx(conn: Any, scope_id: str, ops: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Apply drained ops on ``conn`` inside an already-open write transaction (no new BEGIN)."""
    sid = str(scope_id or "").strip()
    pending = [op for op in ops or () if isinstance(op, Mapping)]
    if conn is None or not sid or not pending:
        return {"ok": True, "scope_id": sid, "applied": 0}
    kv_raw = _b.runtime_kv_get(conn, sid, FINOPS_SCOPE_METRICS_KV, default={}) or {}
    kv: dict[str, Any] = dict(kv_raw) if isinstance(kv_raw, Mapping) else {}
    store = _ff_ensure_store(kv.get(FINOPS_FIELD))
    _ff_apply_ops(store, pending)
    now = _b._now()
    store["updated_ts"] = float(now)
    _ff_finalize_store(store)
    new_kv = dict(kv)
    new_kv[FINOPS_FIELD] = store
    new_kv["updated_ts"] = float(now)
    _b.runtime_kv_set(conn, sid, FINOPS_SCOPE_METRICS_KV, new_kv)
    return {"ok": True, "scope_id": sid, "applied": len(pending), "report": _ff_report_from_store(sid, store)}


def finops_queue_tool_call(
    scope_id: str,
    session_id: str,
    tool_name: str,
    *,
    role: str = "",
    role_profile: str = "",
    rejected: bool = False,
    is_orchestrator: bool | None = None,
) -> dict[str, Any]:
    """Queue one tool-call attribution in RAM; persisted on the next coalesced flush."""
    name = str(tool_name or "").strip()
    if not name:
        return {"ok": False, "error": "tool_name_required"}
    sid = str(scope_id or "").strip()
    if not sid:
        return {"ok": False, "error": "scope_id_required"}
    seat_id = str(session_id or "").strip() or "unknown"
    protocol = finops_is_protocol_tool(name)
    orch = bool(is_orchestrator) if is_orchestrator is not None else finops_is_orchestrator(role, role_profile)
    _ff_queue_pending(
        sid,
        {
            "kind": "tool",
            "seat_id": seat_id,
            "name": name,
            "protocol": protocol,
            "rejected": bool(rejected),
            "orch": orch,
            "role": str(role or ""),
            "role_profile": str(role_profile or ""),
        },
    )
    finops_note_turn_tool(sid, seat_id, name)
    return {"ok": True, "scope_id": sid, "queued": True}


def finops_record_tool_call(
    conn: Any,
    scope_id: str,
    session_id: str,
    tool_name: str,
    *,
    role: str = "",
    role_profile: str = "",
    rejected: bool = False,
    is_orchestrator: bool | None = None,
) -> dict[str, Any]:
    """Attribute one tool call to its seat/role and to domain vs. protocol buckets."""
    name = str(tool_name or "").strip()
    if not name:
        return {"ok": False, "error": "tool_name_required"}
    sid = str(scope_id or "").strip()
    seat_id = str(session_id or "").strip() or "unknown"
    protocol = finops_is_protocol_tool(name)
    orch = bool(is_orchestrator) if is_orchestrator is not None else finops_is_orchestrator(role, role_profile)
    op = {
        "kind": "tool",
        "seat_id": seat_id,
        "name": name,
        "protocol": protocol,
        "rejected": bool(rejected),
        "orch": orch,
        "role": str(role or ""),
        "role_profile": str(role_profile or ""),
    }

    def _mutate(store: dict[str, Any]) -> None:
        _ff_apply_op(store, op)

    res = _ff_mutate(conn, sid, _mutate)
    if res.get("ok"):
        finops_note_turn_tool(sid, seat_id, name)
    return res


def _ff_usage_op(
    scope_id: str,
    session_id: str,
    *,
    tokens_in: Any = 0,
    tokens_out: Any = 0,
    cache_read: Any = 0,
    cache_write: Any = 0,
    reasoning_tokens: Any = 0,
    wall_active_s: Any = 0.0,
    reported_cost_usd: Any = None,
    estimated_api_equiv_usd: Any = None,
    role: str = "",
    role_profile: str = "",
    is_orchestrator: bool | None = None,
    protocol_only_turn: bool | None = None,
    consume_turn: bool = True,
) -> dict[str, Any]:
    sid = str(scope_id or "").strip()
    seat_id = str(session_id or "").strip() or "unknown"
    orch = bool(is_orchestrator) if is_orchestrator is not None else finops_is_orchestrator(role, role_profile)
    if protocol_only_turn is None:
        kind = finops_consume_turn_kind(sid, seat_id) if consume_turn else ""
        proto_only = kind == "protocol_only"
    else:
        proto_only = bool(protocol_only_turn)
        if consume_turn:
            finops_clear_turn_tools(sid, seat_id)
    reported = None if reported_cost_usd is None else max(0.0, float(reported_cost_usd))
    estimated = None if estimated_api_equiv_usd is None else max(0.0, float(estimated_api_equiv_usd))
    return {
        "kind": "usage",
        "seat_id": seat_id,
        "orch": orch,
        "proto_only": proto_only,
        "role": str(role or ""),
        "role_profile": str(role_profile or ""),
        "tokens_in": max(0, int(tokens_in or 0)),
        "tokens_out": max(0, int(tokens_out or 0)),
        "cache_read": max(0, int(cache_read or 0)),
        "cache_write": max(0, int(cache_write or 0)),
        "reasoning_tokens": max(0, int(reasoning_tokens or 0)),
        "wall_active_s": max(0.0, float(wall_active_s or 0.0)),
        "reported_cost_usd": reported,
        "estimated_api_equiv_usd": estimated,
    }


def finops_record_usage(
    conn: Any,
    scope_id: str,
    session_id: str,
    *,
    tokens_in: Any = 0,
    tokens_out: Any = 0,
    cache_read: Any = 0,
    cache_write: Any = 0,
    reasoning_tokens: Any = 0,
    wall_active_s: Any = 0.0,
    reported_cost_usd: Any = None,
    estimated_api_equiv_usd: Any = None,
    role: str = "",
    role_profile: str = "",
    is_orchestrator: bool | None = None,
    protocol_only_turn: bool | None = None,
    consume_turn: bool = True,
) -> dict[str, Any]:
    """Attribute one API response's token/time/cost deltas to a seat and role."""
    sid = str(scope_id or "").strip()
    op = _ff_usage_op(
        sid,
        session_id,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        cache_read=cache_read,
        cache_write=cache_write,
        reasoning_tokens=reasoning_tokens,
        wall_active_s=wall_active_s,
        reported_cost_usd=reported_cost_usd,
        estimated_api_equiv_usd=estimated_api_equiv_usd,
        role=role,
        role_profile=role_profile,
        is_orchestrator=is_orchestrator,
        protocol_only_turn=protocol_only_turn,
        consume_turn=consume_turn,
    )

    def _mutate(store: dict[str, Any]) -> None:
        _ff_apply_op(store, op)

    try:
        return _ff_mutate(conn, sid, _mutate)
    except Exception as exc:
        return {"ok": False, "error": f"forensics_usage_failed: {type(exc).__name__}"}


def finops_queue_usage(
    scope_id: str,
    session_id: str,
    *,
    tokens_in: Any = 0,
    tokens_out: Any = 0,
    cache_read: Any = 0,
    cache_write: Any = 0,
    reasoning_tokens: Any = 0,
    wall_active_s: Any = 0.0,
    reported_cost_usd: Any = None,
    estimated_api_equiv_usd: Any = None,
    role: str = "",
    role_profile: str = "",
    is_orchestrator: bool | None = None,
    protocol_only_turn: bool | None = None,
    consume_turn: bool = True,
) -> dict[str, Any]:
    """Queue one API response's attribution in RAM; persisted on the next coalesced flush."""
    sid = str(scope_id or "").strip()
    if not sid:
        return {"ok": False, "error": "scope_id_required"}
    op = _ff_usage_op(
        sid,
        session_id,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        cache_read=cache_read,
        cache_write=cache_write,
        reasoning_tokens=reasoning_tokens,
        wall_active_s=wall_active_s,
        reported_cost_usd=reported_cost_usd,
        estimated_api_equiv_usd=estimated_api_equiv_usd,
        role=role,
        role_profile=role_profile,
        is_orchestrator=is_orchestrator,
        protocol_only_turn=protocol_only_turn,
        consume_turn=consume_turn,
    )
    _ff_queue_pending(sid, op)
    return {"ok": True, "scope_id": sid, "queued": True}


def finops_compute_resumption_idle_gap(conn: Any, scope_id: str, *, now: Any = None, exclude_session: str = "") -> float:
    """Seconds between the latest seat finish (``last_turn_end_ts``/``stopped_ts``) and ``now``."""
    sid = str(scope_id or "").strip()
    if conn is None or not sid:
        return 0.0
    now_ts = float(now) if now is not None else float(_b._now())
    try:
        rows = conn.execute(
            "SELECT child_session, COALESCE(last_turn_end_ts, 0.0) AS turn_end, COALESCE(stopped_ts, 0.0) AS stop_ts"
            " FROM roster WHERE scope_id=?",
            (sid,),
        ).fetchall()
    except Exception:
        return 0.0
    ex = str(exclude_session or "").strip()
    latest = 0.0
    for row in rows or []:
        try:
            cs = str(row[0] if not hasattr(row, "keys") else row["child_session"])
            turn_end = float(row[1] if not hasattr(row, "keys") else row["turn_end"])
            stop_ts = float(row[2] if not hasattr(row, "keys") else row["stop_ts"])
        except Exception:
            continue
        if ex and cs == ex:
            continue
        finished = max(turn_end or 0.0, stop_ts or 0.0)
        if 0.0 < finished <= now_ts:
            latest = max(latest, finished)
    if latest <= 0.0:
        return 0.0
    return round(max(0.0, now_ts - latest), 6)


def finops_record_resumption_idle_gap(
    conn: Any,
    scope_id: str,
    *,
    idle_gap_s: Any = None,
    session_id: str = "",
    role: str = "",
    role_profile: str = "",
    now: Any = None,
) -> dict[str, Any]:
    """Record one resumption idle gap against the scope, role and waking seat."""
    sid = str(scope_id or "").strip()
    if idle_gap_s is None:
        gap = finops_compute_resumption_idle_gap(conn, sid, now=now)
    else:
        gap = round(max(0.0, float(idle_gap_s or 0.0)), 6)
    seat_id = str(session_id or "").strip()

    def _mutate(store: dict[str, Any]) -> None:
        _ff_bump(store["totals"], "resumption_idle_gap_s", gap)
        if role or role_profile:
            rrec = _ff_role(store, role, role_profile)
            _ff_bump(rrec["counters"], "resumption_idle_gap_s", gap)
        if seat_id:
            seat = _ff_seat(store, seat_id, role=role, role_profile=role_profile)
            _ff_bump(seat["counters"], "resumption_idle_gap_s", gap)

    return _ff_mutate(conn, sid, _mutate)


def finops_record_wake_idle_gap(
    conn: Any,
    scope_id: str,
    session_id: str,
    *,
    role: str = "",
    role_profile: str = "",
    now: Any = None,
    exclude_session: str = "",
) -> dict[str, Any]:
    """Compute and record the dead time right before a seat is woken (called by ``wake_steer``)."""
    gap = finops_compute_resumption_idle_gap(conn, scope_id, now=now, exclude_session=exclude_session)
    return finops_record_resumption_idle_gap(
        conn,
        scope_id,
        idle_gap_s=gap,
        session_id=session_id,
        role=role,
        role_profile=role_profile,
        now=now,
    )


def finops_note_turn_tool(scope_id: str, session_id: str, tool_name: str) -> None:
    """Track tool kinds since the last API response so protocol-only turns can be priced."""
    sid = str(scope_id or "").strip()
    sess = str(session_id or "").strip()
    if not sid or not sess:
        return
    kind = "protocol" if finops_is_protocol_tool(tool_name) else "domain"
    key = (sid, sess)
    with _FINOPS_TURN_LOCK:
        rec = _FINOPS_TURN_TOOLS.setdefault(key, {"protocol": 0, "domain": 0})
        rec[kind] = int(rec.get(kind) or 0) + 1
        while len(_FINOPS_TURN_TOOLS) > 2048:
            _FINOPS_TURN_TOOLS.pop(next(iter(_FINOPS_TURN_TOOLS)))


def finops_consume_turn_kind(scope_id: str, session_id: str) -> str:
    """Pop the tool kinds seen since the last API response: ``protocol_only``/``domain_only``/``mixed``/``""``."""
    key = (str(scope_id or "").strip(), str(session_id or "").strip())
    if not key[0] or not key[1]:
        return ""
    with _FINOPS_TURN_LOCK:
        rec = _FINOPS_TURN_TOOLS.pop(key, None)
    if not rec:
        return ""
    proto = int(rec.get("protocol") or 0)
    domain = int(rec.get("domain") or 0)
    if proto > 0 and domain == 0:
        return "protocol_only"
    if domain > 0 and proto == 0:
        return "domain_only"
    if proto > 0 and domain > 0:
        return "mixed"
    return ""


def finops_clear_turn_tools(scope_id: str, session_id: str) -> None:
    key = (str(scope_id or "").strip(), str(session_id or "").strip())
    if not key[0] or not key[1]:
        return
    with _FINOPS_TURN_LOCK:
        _FINOPS_TURN_TOOLS.pop(key, None)


def reset_finops_state_for_tests() -> None:
    """Clear the in-RAM per-turn tool tracker (tests only)."""
    with _FINOPS_TURN_LOCK:
        _FINOPS_TURN_TOOLS.clear()
    with _FINOPS_PENDING_LOCK:
        _FINOPS_PENDING_OPS.clear()
