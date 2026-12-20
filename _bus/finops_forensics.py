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
import re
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


# ── Wave 30.1C — exact interval-union gap math + seat token reconciliation ──
_TOKEN_ROLE_BUCKET_KEYS: tuple[str, ...] = (
    "primary_session_tokens",
    "coordinator_seat_tokens",
    "worker_seat_tokens",
    "judge_seat_tokens",
)
_JUDGE_TOKEN_HINTS: frozenset[str] = frozenset(
    {"verifier", "critic", "breaker", "auditor", "judge", "reviewer", "security", "perf"}
)
_PRIMARY_TOKEN_HINTS: frozenset[str] = frozenset({"primary", "owner", "primary_session"})
_COORD_TOKEN_HINTS: frozenset[str] = frozenset(
    {"coordinator", "orchestrator", "lead", "manager", "parent", "sub-coordinator"}
)
_ACTIVE_ROSTER_STATES: frozenset[str] = frozenset(
    {"active", "spawning", "starting", "running", "working"}
)


def _sync_wait_active_for_scope(scope_id: str) -> bool:
    """Best-effort, fail-safe check for an active in-tool wait=True baton slice."""
    sid = str(scope_id or "").strip()
    if not sid:
        return False
    with contextlib.suppress(Exception):
        import importlib

        root = (__package__ or "").rpartition(".")[0]
        for dotted in ([f"{root}._runner.sync_baton"] if root else []) + ["_runner.sync_baton"]:
            try:
                mod = importlib.import_module(dotted)
            except Exception:
                mod = None
            if mod is not None:
                fn = getattr(mod, "sync_wait_active", None)
                if callable(fn):
                    return bool(fn(sid))
    return False


def _ff_is_primary_row(row: Mapping[str, Any]) -> bool:
    if _ff_bucket_for_seat(row) == "primary_session_tokens":
        return True
    sid = str(row.get("session_id") or "").strip().lower()
    return sid in ("primary", "local", "owner", "primary_session")


def _ff_merge_seat_pair(dst: dict[str, Any], src: Mapping[str, Any]) -> dict[str, Any]:
    """Fold *src* seat counters/tools into *dst*, preferring the richer active identity."""
    dst_tok = int(dst.get("total_tokens") or _ff_tokens_total(dst))
    src_tok = int(src.get("total_tokens") or _ff_tokens_total(src))
    dst_act = float(dst.get("wall_active_s") or 0.0)
    src_act = float(src.get("wall_active_s") or 0.0)
    src_richer = (src_tok > dst_tok) or (src_tok == dst_tok and src_act > dst_act)
    if src_richer:
        for meta_k in ("session_id", "role", "role_profile"):
            val = str(src.get(meta_k) or "").strip()
            if val:
                dst[meta_k] = val
    else:
        for meta_k in ("role", "role_profile"):
            if not str(dst.get(meta_k) or "").strip():
                val = str(src.get(meta_k) or "").strip()
                if val:
                    dst[meta_k] = val
    dst["is_orchestrator"] = bool(dst.get("is_orchestrator") or src.get("is_orchestrator"))
    for k in FINOPS_COUNTER_KEYS:
        _ff_bump(dst, k, src.get(k))
    dst["total_tokens"] = _ff_tokens_total(dst)
    dst["orchestration_overhead_ratio"] = _ff_overhead_ratio(dst)
    pt = dst.setdefault("protocol_tools", {})
    for name, cnt in (src.get("protocol_tools") or {}).items():
        pt[name] = int(pt.get(name) or 0) + int(cnt or 0)
    dt = dst.setdefault("domain_tools", {})
    for name, cnt in (src.get("domain_tools") or {}).items():
        dt[name] = int(dt.get(name) or 0) + int(cnt or 0)
    return dst


def _ff_dedupe_seats(seats: Iterable[Mapping[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """Deduplicate identical session_ids and duplicate Primary rows (e.g. active=0 wait-slice row)."""
    deduped: list[dict[str, Any]] = []
    by_sid: dict[str, dict[str, Any]] = {}
    primary_row: dict[str, Any] | None = None
    for raw in seats or ():
        if not isinstance(raw, Mapping):
            continue
        row = dict(raw)
        row["protocol_tools"] = dict(raw.get("protocol_tools") or {})
        row["domain_tools"] = dict(raw.get("domain_tools") or {})
        sid = str(row.get("session_id") or "").strip() or "unknown"
        row["session_id"] = sid
        row["total_tokens"] = _ff_tokens_total(row)
        row["orchestration_overhead_ratio"] = _ff_overhead_ratio(row)
        is_primary = _ff_is_primary_row(row)
        if sid in by_sid:
            _ff_merge_seat_pair(by_sid[sid], row)
            continue
        if is_primary:
            if primary_row is None:
                primary_row = row
                by_sid[sid] = row
                deduped.append(row)
            else:
                old_sid = str(primary_row.get("session_id") or "")
                _ff_merge_seat_pair(primary_row, row)
                new_sid = str(primary_row.get("session_id") or old_sid)
                if new_sid != old_sid:
                    by_sid.pop(old_sid, None)
                    by_sid[new_sid] = primary_row
            continue
        by_sid[sid] = row
        deduped.append(row)
    return deduped, by_sid


def finops_merge_active_intervals(intervals: Any) -> list[tuple[float, float]]:
    """Merge overlapping ``[start_ts, end_ts]`` active intervals into a disjoint union."""
    parsed: list[tuple[float, float]] = []
    for iv in intervals or ():
        s: Any = None
        e: Any = None
        if isinstance(iv, Mapping):
            s = iv.get("start_ts", iv.get("start"))
            e = iv.get("end_ts", iv.get("end"))
        elif isinstance(iv, (list, tuple)) and len(iv) >= 2:
            s, e = iv[0], iv[1]
        try:
            start = float(s)
            end = float(e)
        except (TypeError, ValueError):
            continue
        if end < start:
            start, end = end, start
        if end <= start:
            continue
        parsed.append((start, end))
    if not parsed:
        return []
    parsed.sort(key=lambda p: (p[0], p[1]))
    merged: list[list[float]] = [list(parsed[0])]
    for start, end in parsed[1:]:
        if start <= merged[-1][1]:
            if end > merged[-1][1]:
                merged[-1][1] = end
        else:
            merged.append([start, end])
    return [(float(a), float(b)) for a, b in merged]


def finops_union_active_seconds(intervals: Any) -> float:
    """Total seconds of the disjoint union of overlapping active seat intervals."""
    merged = finops_merge_active_intervals(intervals)
    return round(sum(max(0.0, b - a) for a, b in merged), 6)


def finops_bounded_idle_gap(intervals: Any, scope_wall_s: Any) -> dict[str, Any]:
    """Exact ``resumption_idle_gap_s`` bounded by the scope wall clock.

    Merges overlapping parallel seat intervals first, then
    ``gap = max(0.0, scope_wall_s - union_active_s)`` so ``0 <= gap <= wall`` always.
    """
    try:
        wall = max(0.0, float(scope_wall_s or 0.0))
    except (TypeError, ValueError):
        wall = 0.0
    merged = finops_merge_active_intervals(intervals)
    union_active = round(sum(max(0.0, b - a) for a, b in merged), 6)
    gap = round(max(0.0, wall - union_active), 6)
    if gap > wall:
        gap = wall
    return {
        "scope_wall_s": round(wall, 6),
        "active_union_s": union_active,
        "resumption_idle_gap_s": gap,
        "merged_intervals": [{"start_ts": a, "end_ts": b} for a, b in merged],
    }


def _ff_bucket_for_seat(seat: Mapping[str, Any]) -> str:
    role = str(seat.get("role") or "").strip().lower().lstrip("@")
    profile = str(seat.get("role_profile") or "").strip().lower().lstrip("@")
    blob = f"{role} {profile}".strip()
    tokens = sorted({t for t in re.split(r"[^a-z0-9_-]+", blob) if t}) if blob else []
    tokenset = set(tokens)
    if tokenset & _PRIMARY_TOKEN_HINTS or ("primary" in blob):
        return "primary_session_tokens"
    if tokenset & _JUDGE_TOKEN_HINTS:
        return "judge_seat_tokens"
    if tokenset & _COORD_TOKEN_HINTS or "coordinator" in blob or "orchestrator" in blob:
        return "coordinator_seat_tokens"
    if seat.get("is_orchestrator"):
        return "coordinator_seat_tokens"
    return "worker_seat_tokens"


def finops_token_role_sums(seats: Any, total_tokens: Any = None) -> dict[str, int]:
    """Split seat tokens into primary/coordinator/worker/judge buckets summing to total tokens."""
    buckets = {k: 0 for k in _TOKEN_ROLE_BUCKET_KEYS}
    for seat in seats or ():
        if not isinstance(seat, Mapping):
            continue
        tok = seat.get("total_tokens")
        if tok is None:
            tok = _ff_tokens_total(seat)
        try:
            t = max(0, int(tok or 0))
        except (TypeError, ValueError):
            t = 0
        buckets[_ff_bucket_for_seat(seat)] += t
    if total_tokens is not None:
        try:
            total = max(0, int(total_tokens or 0))
        except (TypeError, ValueError):
            total = 0
        diff = total - sum(buckets.values())
        if diff:
            buckets["worker_seat_tokens"] = max(0, buckets["worker_seat_tokens"] + diff)
    return buckets


def _ff_overhead_ratio(totals: Mapping[str, Any]) -> float | None:
    total = _ff_tokens_total(totals)
    if total <= 0:
        return None
    domain_calls = int(totals.get("domain_tool_calls") or 0)
    overhead = int(totals.get("orchestrator_seat_tokens") or 0) + int(totals.get("protocol_turn_tokens") or 0)
    # Guard against pre-build "100% overhead" when zero domain work has run yet.
    if domain_calls <= 0 and overhead >= total:
        return None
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
    if not isinstance(seat, dict) and _ff_is_primary_row(
        {"session_id": sid, "role": role, "role_profile": role_profile}
    ):
        for existing in sessions.values():
            if isinstance(existing, dict) and _ff_is_primary_row(existing):
                seat = existing
                break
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
    if isinstance(store.get("span"), dict):
        span_d = store["span"]
        totals["resumption_idle_gap_s"] = round(
            max(0.0, min(float(span_d.get("resumption_idle_gap_s") or 0.0), float(span_d.get("scope_wall_s") or 0.0))),
            6,
        )
    raw_seats: list[dict[str, Any]] = []
    span_diag = store.get("span") if isinstance(store.get("span"), dict) else None
    max_gap = (
        round(
            max(0.0, min(float(span_diag.get("resumption_idle_gap_s") or 0.0), float(span_diag.get("scope_wall_s") or 0.0))),
            6,
        )
        if span_diag
        else None
    )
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
        raw_seats.append(row)
    seats, by_session = _ff_dedupe_seats(raw_seats)
    if max_gap is not None:
        for row in seats:
            if float(row.get("resumption_idle_gap_s") or 0.0) > max_gap:
                row["resumption_idle_gap_s"] = max_gap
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
    if max_gap is not None:
        totals["resumption_idle_gap_s"] = max_gap
    bucket_sums = finops_token_role_sums(seats, totals.get("total_tokens"))
    totals_with_buckets = {**totals, **bucket_sums}
    out.update(
        {
            "found": True,
            "version": int(store.get("v") or FINOPS_VERSION),
            "updated_ts": float(store.get("updated_ts") or 0.0),
            "totals": totals_with_buckets,
            "by_session": by_session,
            "by_role": by_role,
            "seats": seats,
            "protocol_tools": dict(store.get("protocol_tools") or {}),
            "domain_tools": dict(store.get("domain_tools") or {}),
            **bucket_sums,
        }
    )
    if span_diag:
        out["span_diagnostics"] = dict(span_diag)
    return out


def finops_empty_report(scope_id: str = "") -> dict[str, Any]:
    """Zeroed, schema-stable forensics report for a scope with no recorded attribution yet."""
    return {
        "ok": True,
        "scope_id": str(scope_id or "").strip(),
        "found": False,
        "version": FINOPS_VERSION,
        "updated_ts": 0.0,
        "totals": {**finops_empty_counters(), **{k: 0 for k in _TOKEN_ROLE_BUCKET_KEYS}},
        "by_session": {},
        "by_role": {},
        "seats": [],
        "protocol_tools": {},
        "domain_tools": {},
        "primary_session_tokens": 0,
        "coordinator_seat_tokens": 0,
        "worker_seat_tokens": 0,
        "judge_seat_tokens": 0,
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
    bucket_sums = finops_token_role_sums(seats, totals["total_tokens"])
    totals.update(bucket_sums)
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
            **bucket_sums,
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
    """Seconds between the latest seat finish (``last_turn_end_ts``/``stopped_ts``) and ``now``.

    Returns ``0.0`` while an in-tool ``wait=True`` baton slice is active for *scope_id* or while
    any non-excluded subagent is actively executing (``state`` active/running/working/spawning
    with ``0 < started_ts <= now`` and not yet stopped/turn-finished), so wait slices and active
    LLM thinking/tool execution are never miscounted as idle resumption gaps.
    """
    sid = str(scope_id or "").strip()
    if conn is None or not sid:
        return 0.0
    if _sync_wait_active_for_scope(sid):
        return 0.0
    now_ts = float(now) if now is not None else float(_b._now())
    try:
        rows = conn.execute(
            "SELECT child_session, COALESCE(started_ts, 0.0) AS start_ts,"
            " COALESCE(last_turn_end_ts, 0.0) AS turn_end,"
            " COALESCE(stopped_ts, 0.0) AS stop_ts,"
            " COALESCE(state, '') AS st"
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
            start_ts = float((row[1] if not hasattr(row, "keys") else row["start_ts"]) or 0.0)
            turn_end = float((row[2] if not hasattr(row, "keys") else row["turn_end"]) or 0.0)
            stop_ts = float((row[3] if not hasattr(row, "keys") else row["stop_ts"]) or 0.0)
            state_low = str((row[4] if not hasattr(row, "keys") else row["st"]) or "").strip().lower()
        except Exception:
            continue
        if ex and cs == ex:
            continue
        # Active subagent execution (including thinking/decoding before first tool call) is NOT idle.
        still_running = (
            state_low in _ACTIVE_ROSTER_STATES
            and 0.0 < start_ts <= now_ts
            and (stop_ts <= 0.0 or stop_ts > now_ts)
            and (turn_end <= 0.0 or turn_end < start_ts)
        )
        if still_running:
            return 0.0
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
        span = store.get("span") if isinstance(store.get("span"), dict) else None
        eff_gap = gap
        if span:
            allowed = max(0.0, float(span.get("resumption_idle_gap_s") or 0.0))
            cur = float(store["totals"].get("resumption_idle_gap_s") or 0.0)
            eff_gap = round(max(0.0, min(gap, allowed - cur)), 6)
        _ff_bump(store["totals"], "resumption_idle_gap_s", eff_gap)
        if role or role_profile:
            rrec = _ff_role(store, role, role_profile)
            _ff_bump(rrec["counters"], "resumption_idle_gap_s", eff_gap)
        if seat_id:
            seat = _ff_seat(store, seat_id, role=role, role_profile=role_profile)
            _ff_bump(seat["counters"], "resumption_idle_gap_s", eff_gap)

    return _ff_mutate(conn, sid, _mutate)


def finops_compute_bounded_idle_gap(
    conn: Any,
    scope_id: str,
    *,
    intervals: Any = None,
    wall_s: Any = None,
    now: Any = None,
) -> dict[str, Any]:
    """Compute ``resumption_idle_gap_s`` from overlapping seat intervals, bounded by wall.

    Without explicit *intervals*, active spans come from roster rows
    ``[started_ts, COALESCE(last_turn_end_ts, stopped_ts, now)]``. *wall_s* defaults to the
    scope's ``created_ts .. COALESCE(closed_ts, now)`` span. Returns
    ``{scope_wall_s, active_union_s, resumption_idle_gap_s, merged_intervals, intervals}`` with
    the invariant ``0 <= resumption_idle_gap_s <= scope_wall_s``.
    """
    sid = str(scope_id or "").strip()
    now_ts = float(now) if now is not None else float(_b._now())
    spans: list[Any] = list(intervals) if intervals is not None else []
    scope_wall = 0.0
    scope_created = 0.0
    scope_closed = 0.0
    if conn is not None and sid:
        with contextlib.suppress(Exception):
            row = conn.execute("SELECT created_ts, closed_ts FROM scopes WHERE scope_id = ?", (sid,)).fetchone()
            if row is not None:
                scope_created = float((row["created_ts"] if hasattr(row, "keys") else row[0]) or 0.0)
                scope_closed = float((row["closed_ts"] if hasattr(row, "keys") else row[1]) or 0.0)
        if intervals is None:
            def _append_span(raw_st: float, raw_end: float) -> None:
                if raw_st <= 0.0:
                    return
                st = max(raw_st, scope_created) if scope_created > 0.0 else raw_st
                end = raw_end if raw_end > 0.0 else now_ts
                if scope_closed > scope_created > 0.0:
                    end = min(end, scope_closed)
                if end > st:
                    spans.append({"start_ts": st, "end_ts": min(end, max(now_ts, end))})

            with contextlib.suppress(Exception):
                rows = conn.execute(
                    "SELECT started_ts, COALESCE(last_turn_end_ts, 0.0) AS turn_end, COALESCE(stopped_ts, 0.0) AS stop_ts"
                    " FROM roster WHERE scope_id = ?",
                    (sid,),
                ).fetchall()
                for r in rows or []:
                    try:
                        st = float((r["started_ts"] if hasattr(r, "keys") else r[0]) or 0.0)
                        te = float((r["turn_end"] if hasattr(r, "keys") else r[1]) or 0.0)
                        ts = float((r["stop_ts"] if hasattr(r, "keys") else r[2]) or 0.0)
                        # Full subagent lifecycle span (started_ts/spawn -> stopped_ts/stop),
                        # covering LLM thinking/decoding before the first tool call.
                        end = max(te, ts) or now_ts
                        _append_span(st, end)
                    except (TypeError, ValueError):
                        continue
            # Additive step-level spawn->stop lifecycle fallback for any step whose roster row
            # lacked timestamps or ended before its stop event.
            with contextlib.suppress(Exception):
                srows = conn.execute(
                    "SELECT COALESCE(started_ts, 0.0) AS start_ts, COALESCE(ended_ts, 0.0) AS done_ts"
                    " FROM steps WHERE scope_id = ?",
                    (sid,),
                ).fetchall()
                for r in srows or []:
                    try:
                        st = float((r["start_ts"] if hasattr(r, "keys") else r[0]) or 0.0)
                        dt = float((r["done_ts"] if hasattr(r, "keys") else r[1]) or 0.0)
                        _append_span(st, dt or now_ts)
                    except (TypeError, ValueError):
                        continue
    if wall_s is not None:
        with contextlib.suppress(Exception):
            scope_wall = max(0.0, float(wall_s or 0.0))
    if scope_wall <= 0.0 and scope_created > 0.0:
        end_ts = scope_closed if scope_closed > scope_created else max(now_ts, scope_created)
        scope_wall = max(0.0, end_ts - scope_created)
    metrics = finops_bounded_idle_gap(spans, scope_wall)
    metrics["intervals"] = spans
    return metrics


def finops_record_active_spans(
    conn: Any,
    scope_id: str,
    intervals: Any = None,
    *,
    scope_wall_s: Any = None,
    now: Any = None,
) -> dict[str, Any]:
    """Record exact span-union active time and the bounded idle gap on the scope report."""
    sid = str(scope_id or "").strip()
    metrics = finops_compute_bounded_idle_gap(
        conn, sid, intervals=intervals, wall_s=scope_wall_s, now=now
    )

    def _mutate(store: dict[str, Any]) -> None:
        max_gap = round(float(metrics["resumption_idle_gap_s"] or 0.0), 6)
        store["span"] = {
            "scope_wall_s": metrics["scope_wall_s"],
            "active_union_s": metrics["active_union_s"],
            "resumption_idle_gap_s": max_gap,
            "merged_intervals": metrics["merged_intervals"],
        }
        store["totals"]["resumption_idle_gap_s"] = max_gap
        for group_key in ("by_session", "by_role"):
            grp = store.get(group_key)
            if not isinstance(grp, dict):
                continue
            for rec in grp.values():
                if isinstance(rec, dict) and isinstance(rec.get("counters"), dict):
                    cur_g = float(rec["counters"].get("resumption_idle_gap_s") or 0.0)
                    if cur_g > max_gap:
                        rec["counters"]["resumption_idle_gap_s"] = max_gap

    res = _ff_mutate(conn, sid, _mutate)
    if isinstance(res, dict):
        res["span_diagnostics"] = dict(metrics)
    return res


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
