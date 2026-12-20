"""Wave 28.16 — *PROTEA* backward fault locator for ``@kaizen``.

When a swarm run wastes turns, spins or conflicts, the failure visible at the
last step is rarely the step that caused it: an earlier upstream step dropped a
fact or constraint and every downstream step inherited the loss. PROTEA traces
backward up the step DAG from the failing step and returns the **earliest
upstream step** whose output dropped a required fact/constraint.

Input steps may be bus ``steps`` rows or plain dicts. Recognised keys:

* identity: ``step_id`` / ``id``
* edges: ``depends_on`` / ``depends_on_json`` / ``parents`` (ids or
  ``{"step_id": ...}``), or ``edges`` / ``edges_json`` (``{"from": a, "to": b}``)
* facts/constraints: ``facts_in``, ``facts_out`` (lists, JSON strings, or
  ``{"fact": value}`` maps), ``dropped_facts`` / ``dropped_constraints`` /
  ``lost_facts`` (explicit drop declarations)
* status: ``status`` and ``attempt`` (retried/failed upstream steps are the
  fallback signal when no fact lists are recorded)

The entry point is :func:`locate_fault` (aliases :func:`protea_locate`,
:func:`locate_backward_fault`, :func:`trace_backward`). It never raises.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

FAIL_STATUSES = frozenset({"failed", "error", "blocked", "rejected", "stalled", "regressed", "cancelled"})
RETRY_STATUSES = frozenset({"retry", "retrying", "restarted", "reopened"})


def _get(item: Any, key: str, default: Any = None) -> Any:
    if isinstance(item, Mapping):
        return item.get(key, default)
    try:
        return item[key]  # type: ignore[index]
    except Exception:
        return getattr(item, key, default)


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        try:
            parsed = json.loads(text)
            if isinstance(parsed, list):
                return parsed
            if isinstance(parsed, dict):
                return list(parsed.values())
            return [parsed]
        except (TypeError, ValueError):
            # Comma-separated fallback
            return [part.strip() for part in text.split(",") if part.strip()]
    if isinstance(value, Mapping):
        return list(value.values())
    if isinstance(value, (list, tuple, set)):
        return list(value)
    return [value]


def _fact_key(item: Any) -> str:
    if isinstance(item, Mapping):
        for key in ("id", "key", "name", "fact", "constraint", "value"):
            if key in item and item[key] is not None:
                if key == "value":
                    continue
                return str(item[key]).strip()
        return json.dumps(item, sort_keys=True, ensure_ascii=False)
    text = str(item).strip()
    return text


def _facts(item: Any, *keys: str) -> set[str]:
    out: set[str] = set()
    for key in keys:
        for raw in _as_list(_get(item, key)):
            fact = _fact_key(raw)
            if fact:
                out.add(fact)
    return out


def _normalize_steps(steps: Any) -> tuple[list[dict[str, Any]], dict[int, dict[str, Any]]]:
    raw_list: list[Any]
    if isinstance(steps, Mapping):
        raw_list = list(steps.values())
    elif isinstance(steps, (list, tuple)):
        raw_list = list(steps)
    else:
        raw_list = []
    normalized: list[dict[str, Any]] = []
    by_id: dict[int, dict[str, Any]] = {}
    for idx, raw in enumerate(raw_list):
        if raw is None:
            continue
        raw_id = _get(raw, "step_id", _get(raw, "id", None))
        try:
            step_id = int(raw_id)
        except (TypeError, ValueError):
            step_id = idx + 1
        status = str(_get(raw, "status", "") or "").strip().lower()
        try:
            attempt = int(_get(raw, "attempt", 1) or 1)
        except (TypeError, ValueError):
            attempt = 1
        parents_raw = _as_list(_get(raw, "depends_on", _get(raw, "depends_on_json", _get(raw, "parents"))))
        edge_parents: list[Any] = []
        for edge in _as_list(_get(raw, "edges", _get(raw, "edges_json"))):
            if isinstance(edge, Mapping):
                to_id = _get(edge, "to", _get(edge, "dst", _get(edge, "child")))
                from_id = _get(edge, "from", _get(edge, "src", _get(edge, "parent")))
                if to_id is None or _coerce_id(to_id) == step_id:
                    edge_parents.append(from_id)
        parents: set[int] = set()
        for cand in parents_raw:
            if isinstance(cand, Mapping):
                cand = _get(cand, "step_id", _get(cand, "id", _get(cand, "from")))
            pid = _coerce_id(cand)
            if pid is not None and pid != step_id:
                parents.add(pid)
        for cand in edge_parents:
            pid = _coerce_id(cand)
            if pid is not None and pid != step_id:
                parents.add(pid)
        rec = {
            "step_id": step_id,
            "index": idx,
            "status": status,
            "attempt": attempt,
            "parents": sorted(parents),
            "facts_in": _facts(raw, "facts_in", "facts_in_json", "constraints_in", "constraints_in_json"),
            "facts_out": _facts(raw, "facts_out", "facts_out_json", "constraints_out", "constraints_out_json", "facts", "constraints"),
            "declared_drops": _facts(raw, "dropped_facts", "dropped_constraints", "lost_facts", "facts_dropped", "facts_lost"),
            "required": _facts(raw, "required_facts", "missing_facts", "required_constraints", "missing_constraints"),
            "role": str(_get(raw, "role_profile", _get(raw, "role", "")) or ""),
            "name": str(_get(raw, "name", "") or ""),
        }
        normalized.append(rec)
        by_id[step_id] = rec
    return normalized, by_id


def _coerce_id(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _ancestors(failing_id: int, by_id: dict[int, dict[str, Any]]) -> tuple[set[int], dict[int, int]]:
    """Return ``(ancestor_ids, distance_from_failing)`` walking parents backward."""
    dist: dict[int, int] = {}
    frontier = [failing_id]
    seen = {failing_id}
    depth = 0
    while frontier:
        depth += 1
        nxt: list[int] = []
        for sid in frontier:
            rec = by_id.get(sid)
            if not rec:
                continue
            for parent in rec.get("parents", []):
                if parent in by_id and parent not in seen:
                    seen.add(parent)
                    dist[parent] = depth
                    nxt.append(parent)
        frontier = nxt
        if depth > max(64, len(by_id) + 1):
            break
    return set(dist), dist


def _topo_rank(by_id: dict[int, dict[str, Any]]) -> dict[int, int]:
    """Deterministic topological order (parents first, ties by step_id)."""
    remaining = {sid: set(rec.get("parents", [])) & set(by_id) for sid, rec in by_id.items()}
    order: list[int] = []
    ready = sorted(sid for sid, parents in remaining.items() if not parents)
    guard = 0
    while ready and guard <= len(by_id) * 2 + 4:
        sid = ready.pop(0)
        order.append(sid)
        for other, parents in remaining.items():
            if sid in parents:
                parents.discard(sid)
                if not parents and other not in order and other not in ready:
                    ready.append(other)
        ready.sort()
        guard += 1
    for sid in sorted(by_id):
        if sid not in order:
            order.append(sid)
    return {sid: idx for idx, sid in enumerate(order)}


def _choose_failing(steps: list[dict[str, Any]], by_id: dict[int, dict[str, Any]], failed_step_id: Any) -> int | None:
    explicit = _coerce_id(failed_step_id)
    if explicit is not None and explicit in by_id:
        return explicit
    fails = [rec for rec in steps if rec["status"] in FAIL_STATUSES]
    if fails:
        # Prefer the furthest downstream failed step.
        rank = _topo_rank(by_id)
        fails.sort(key=lambda r: (rank.get(r["step_id"], 0), r["step_id"]))
        return fails[-1]["step_id"]
    retried = [rec for rec in steps if rec["status"] in RETRY_STATUSES or rec["attempt"] > 1]
    if retried:
        return max(retried, key=lambda r: (r["attempt"], r["step_id"]))["step_id"]
    return None


def locate_fault(
    steps: Any,
    *,
    failed_step_id: Any = None,
    dropped_constraint: Any = None,
    required_facts: Any = None,
    project_facts: Any = None,
) -> dict[str, Any]:
    """Trace backward from the failing step to the earliest upstream dropper.

    Returns a dict with ``fault_step_id`` (or ``None``), ``dropped`` (the facts
    attributed to that fault), ``path`` (topological ancestor chain), and a
    ``candidates`` list of every upstream step that dropped something, earliest
    first. ``reason`` explains which signal was used.
    """
    if steps is not None and not isinstance(steps, (list, tuple, Mapping)):
        return {"ok": False, "fault_step_id": None, "error": "steps must be a list or mapping", "dropped": [], "path": [], "candidates": []}
    normalized, by_id = _normalize_steps(steps)
    if not normalized:
        return {
            "ok": True,
            "fault_step_id": None,
            "dropped": [],
            "missing": [],
            "path": [],
            "candidates": [],
            "reason": "no_steps",
        }
    rank = _topo_rank(by_id)
    ordered = sorted(normalized, key=lambda r: (rank.get(r["step_id"], 0), r["step_id"]))
    failing_id = _choose_failing(ordered, by_id, failed_step_id)
    if failing_id is None:
        return {
            "ok": True,
            "fault_step_id": None,
            "dropped": [],
            "missing": [],
            "path": [],
            "candidates": [],
            "reason": "no_failure_signal",
        }

    failing = by_id[failing_id]
    ancestor_ids, dist = _ancestors(failing_id, by_id)
    ancestors = [rec for rec in ordered if rec["step_id"] in ancestor_ids or rec["step_id"] == failing_id]
    path = [rec["step_id"] for rec in ancestors]

    # Required set: explicit call args, failing step's missing/required declarations, plus any
    # dropped_constraint passed by the caller.
    required: set[str] = set()
    for raw in _as_list(required_facts):
        fact = _fact_key(raw)
        if fact:
            required.add(fact)
    for raw in _as_list(dropped_constraint):
        fact = _fact_key(raw)
        if fact:
            required.add(fact)
    required |= set(failing.get("required") or set())
    project_fact_set = {_fact_key(x) for x in _as_list(project_facts) if _fact_key(x)}

    # Pass 1 — explicit drop declarations (earliest upstream first).
    candidates: list[dict[str, Any]] = []
    for rec in ordered:
        if rec["step_id"] not in ancestor_ids and rec["step_id"] != failing_id:
            continue
        declared = set(rec["declared_drops"])
        if declared:
            candidates.append(
                {
                    "step_id": rec["step_id"],
                    "distance": dist.get(rec["step_id"], 0),
                    "topo_rank": rank.get(rec["step_id"], 0),
                    "dropped": sorted(declared),
                    "reason": "declared_dropped_fact",
                }
            )

    # Pass 2 — inferred drops from facts_in/facts_out (or a step whose output lost a fact that
    # its parent carried while the failing step still required it).
    if not candidates:
        for rec in ordered:
            sid = rec["step_id"]
            if sid not in ancestor_ids and sid != failing_id:
                continue
            facts_in = set(rec["facts_in"])
            facts_out = set(rec["facts_out"])
            parents_recs = [by_id[p] for p in rec["parents"] if p in by_id]
            parent_out: set[str] = set()
            for p in parents_recs:
                parent_out |= set(p["facts_out"])
            upstream_in = facts_in | parent_out
            lost = set()
            if required:
                lost |= (upstream_in & required) - facts_out
                # If the step itself carries the required fact upstream but its output lacks it.
                if facts_in & required and not (facts_out & required):
                    lost |= facts_in & required
            else:
                lost |= upstream_in - facts_out
            # A fact in project_facts that the parent carried but this step dropped also counts.
            if project_fact_set:
                lost |= (parent_out & project_fact_set) - facts_out
            if lost:
                candidates.append(
                    {
                        "step_id": sid,
                        "distance": dist.get(sid, 0),
                        "topo_rank": rank.get(sid, 0),
                        "dropped": sorted(lost),
                        "reason": "inferred_dropped_fact",
                    }
                )

    # Pass 3 — fallback: retried/failed upstream step when no fact ledger exists.
    fallback_reason = ""
    if not candidates:
        weak = [
            rec
            for rec in ordered
            if rec["step_id"] in ancestor_ids
            and (rec["status"] in FAIL_STATUSES or rec["status"] in RETRY_STATUSES or rec["attempt"] > 1)
        ]
        if weak:
            candidates = [
                {
                    "step_id": rec["step_id"],
                    "distance": dist.get(rec["step_id"], 0),
                    "topo_rank": rank.get(rec["step_id"], 0),
                    "dropped": sorted(rec["declared_drops"]),
                    "reason": "upstream_retry_or_failure",
                }
                for rec in weak
            ]
            fallback_reason = "no_fact_ledger_used_upstream_retry_signal"

    # Earliest upstream = lowest topological rank (closest to the root); failing step itself is
    # only chosen when no ancestor dropped anything.
    upstream = [c for c in candidates if c["step_id"] in ancestor_ids]
    pool = upstream or candidates
    if pool:
        pool.sort(key=lambda c: (c["topo_rank"], c["step_id"]))
        fault = pool[0]
        dropped = list(fault.get("dropped") or [])
        reason = fallback_reason or str(fault.get("reason") or "earliest_upstream_drop")
        if len(candidates) > len(upstream) and not upstream:
            reason = "failing_step_only_drop"
        return {
            "ok": True,
            "fault_step_id": fault["step_id"],
            "dropped": dropped,
            "missing": sorted(required) if required else dropped,
            "path": path,
            "candidates": sorted(candidates, key=lambda c: (c["topo_rank"], c["step_id"])),
            "failing_step_id": failing_id,
            "fault_distance": fault.get("distance", 0),
            "reason": reason,
            "role": by_id[fault["step_id"]].get("role", ""),
            "confidence": 0.9 if fault.get("reason") == "declared_dropped_fact" else 0.75 if fault.get("reason") == "inferred_dropped_fact" else 0.5,
        }

    return {
        "ok": True,
        "fault_step_id": None,
        "dropped": [],
        "missing": sorted(required),
        "path": path,
        "candidates": [],
        "failing_step_id": failing_id,
        "reason": "no_upstream_drop_found",
        "confidence": 0.0,
    }


# PROTEA naming and tolerant aliases.
protea_locate = locate_fault
locate_backward_fault = locate_fault
trace_backward = locate_fault
find_fault = locate_fault
locate = locate_fault
protea = locate_fault
trace_fault = locate_fault
