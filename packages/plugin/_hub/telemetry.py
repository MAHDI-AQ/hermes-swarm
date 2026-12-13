"""Live activity/telemetry snapshot collection and telemetry mirroring into the sidecar."""
from __future__ import annotations

import os
import sys
from typing import Any


def _collect_inproc_activity_and_telemetry(root_swarm_id: str = "") -> tuple[int, dict[str, Any], dict[str, Any]]:
    """Best-effort snapshot of in-process LIVE_ACTIVITY and LIVE_TELEMETRY for sidecar mirroring."""
    live_rev = 0
    activity: dict[str, Any] = {}
    tele_sessions: dict[str, Any] = {}
    tele_scopes: dict[str, Any] = {}
    seen_mods: set[int] = set()
    rid = str(root_swarm_id or "").strip()
    for mod in list(sys.modules.values()):
        if mod is None or id(mod) in seen_mods:
            continue
        if not (
            getattr(mod, "PLUGIN_NAME", None) in ("hermes-swarm", "swarm-bus")
            or getattr(mod, "VERSION", None) is not None
        ):
            continue
        seen_mods.add(id(mod))
        act_fn = getattr(mod, "get_live_activity_snapshot", None)
        if callable(act_fn):
            try:
                res = act_fn()
                if isinstance(res, tuple) and len(res) == 2:
                    live_rev = max(live_rev, int(res[0] or 0))
                    if isinstance(res[1], dict):
                        for k, v in res[1].items():
                            if isinstance(v, dict):
                                activity[str(k)] = dict(v)
            except Exception:
                pass
        tele_fn = getattr(mod, "get_live_telemetry", None)
        if callable(tele_fn):
            try:
                try:
                    t_res = tele_fn(root_swarm_id=rid) if rid else tele_fn()
                except TypeError:
                    t_res = tele_fn()
                if isinstance(t_res, dict):
                    sc = t_res.get("scopes") or t_res.get("by_scope")
                    ss = t_res.get("sessions") or t_res.get("by_session")
                    if isinstance(sc, dict):
                        for k, v in sc.items():
                            if isinstance(v, dict):
                                tele_scopes[str(k)] = dict(v)
                    if isinstance(ss, dict):
                        for k, v in ss.items():
                            if isinstance(v, dict):
                                tele_sessions[str(k)] = dict(v)
            except Exception:
                pass
    return live_rev, activity, {"scopes": tele_scopes, "sessions": tele_sessions}


def _flamegraph_edge_kind(condition: Any) -> str:
    """Normalize a declarative edge condition to ``any`` / ``quorum`` / ``on_fail`` (OBS-07)."""
    txt = str(condition or "").strip().lower()
    if not txt or txt in ("*", "any", "always", "any_outcome", "any_result"):
        return "any"
    if any(tok in txt for tok in ("quorum", "n_of", "votes", "majority", "at_least")):
        return "quorum"
    if any(tok in txt for tok in ("fail", "error", "reject", "block", "timeout", "crash", "exhaust")):
        return "on_fail"
    if any(tok in txt for tok in ("pass", "ok", "success", "verified", "done")):
        return "on_pass"
    return "custom"


def _flamegraph_edges(steps: Any) -> list[dict[str, Any]]:
    """Declarative control-flow edges (``edges_json``) as flamegraph-ready records."""
    import json

    id_by_name: dict[str, int] = {}
    for st in steps or []:
        if not isinstance(st, dict):
            continue
        name = str(st.get("name") or "").strip().lower()
        if name:
            id_by_name[name] = int(st.get("step_id") or 0)
    edges: list[dict[str, Any]] = []
    for st in steps or []:
        if not isinstance(st, dict):
            continue
        raw = st.get("edges_json")
        if isinstance(raw, str):
            try:
                raw = json.loads(raw or "[]")
            except Exception:
                raw = []
        if not isinstance(raw, list):
            continue
        src = int(st.get("step_id") or 0)
        for edge in raw:
            if not isinstance(edge, dict):
                continue
            cond = edge.get("condition") if "condition" in edge else edge.get("when", "")
            target = str(edge.get("to_step") or edge.get("target") or "").strip()
            to_id = 0
            if target.isdigit():
                to_id = int(target)
            elif target:
                to_id = int(id_by_name.get(target.lstrip("@").strip().lower(), 0) or 0)
            edges.append(
                {
                    "from_step": src,
                    "to_step": to_id,
                    "to_member": str(edge.get("target_member") or target).lstrip("@").strip(),
                    "kind": _flamegraph_edge_kind(cond),
                    "condition": str(cond or ""),
                    "action": str(edge.get("action") or "warm_reassign"),
                    "max_loops": int(edge.get("max_loops") or 3),
                }
            )
    return edges


def annotate_flamegraph(spans: Any, steps: Any, *, events: Any = None) -> dict[str, Any]:
    """Teach ``/flamegraph`` the room's control flow and retries (OBS-07).

    * ``edges`` — ``any`` / ``quorum`` / ``on_fail`` / ``on_pass`` control-flow edges derived from
      each step's ``edges_json`` (resolved to step ids where the target is a name);
    * ``retry_spans`` — one synthetic span per re-attempt (``attempt`` > 1, or ``*.retry`` events),
      parented to the step span, so a lane's cost/latency is not silently collapsed into one bar;
    * ``edge_counts`` — the per-kind tally clients render as the legend.
    """
    import json

    out_spans = [dict(s) for s in (spans or []) if isinstance(s, dict)]
    step_by_id = {int(s.get("step_id") or 0): s for s in (steps or []) if isinstance(s, dict)}
    step_span = {int(s.get("step_id") or 0): s for s in out_spans if s.get("step_id") is not None}
    edges = _flamegraph_edges(steps)
    edge_counts = {"any": 0, "quorum": 0, "on_fail": 0, "on_pass": 0, "custom": 0}
    for edge in edges:
        edge_counts[edge["kind"]] = int(edge_counts.get(edge["kind"], 0)) + 1

    attempts: dict[int, int] = {}
    for sid, st in step_by_id.items():
        try:
            attempts[sid] = max(1, int(st.get("attempt") or 1))
        except (TypeError, ValueError):
            attempts[sid] = 1
    for ev in events or []:
        if not isinstance(ev, dict):
            continue
        et = str(ev.get("type") or ev.get("event_type") or "")
        if not (et.endswith(".retry") or et in ("step.retry", "verify.retry", "attempt.retry")):
            continue
        try:
            parent = int(ev.get("step_id") or (ev.get("payload") or {}).get("step_id") or 0)
        except (TypeError, ValueError):
            parent = 0
        if parent:
            attempts[parent] = max(int(attempts.get(parent, 1)), int((ev.get("payload") or {}).get("attempt") or 2))

    retry_spans: list[dict[str, Any]] = []
    for sid, n in sorted(attempts.items()):
        if n <= 1:
            continue
        parent_span = step_span.get(sid)
        base_ms = int((parent_span or {}).get("start_ms") or 0)
        dur_ms = int((parent_span or {}).get("dur_ms") or 0)
        for attempt in range(2, n + 1):
            offset = int(dur_ms * (attempt - 1) / max(1, n))
            retry_spans.append(
                {
                    "span_id": f"retry:{sid}:{attempt}",
                    "parent_id": f"step:{sid}",
                    "step_id": sid,
                    "member": str((parent_span or {}).get("member") or ""),
                    "kind": "retry",
                    "title": f"attempt {attempt}/{n}",
                    "status": "retry",
                    "start_ms": base_ms + offset,
                    "dur_ms": 0,
                    "tokens": 0,
                    "cost_usd": 0.0,
                    "is_critical_path": False,
                    "attempt": attempt,
                }
            )
    out_spans.extend(retry_spans)
    return {
        "spans": out_spans,
        "edges": edges,
        "retry_spans": len(retry_spans),
        "edge_counts": edge_counts,
    }


def mirror_live_telemetry_sidecar(
    bus_dir: str | os.PathLike[str],
    telemetry: dict[str, Any] | None = None,
    *,
    activity: dict[str, Any] | None = None,
    root_swarm_id: str = "",
    force: bool = False,
) -> bool:
    """Mirror active turns + live activity + telemetry into ``live_state.json`` (throttled >= 500ms)."""
    if not bus_dir:
        return False
    from . import live_stream as _live_stream_mod
    return _live_stream_mod.LIVE_MEMBER_STREAM.mirror_sidecar(
        bus_dir=bus_dir,
        telemetry=telemetry,
        activity=activity,
        root_swarm_id=root_swarm_id,
        force=force,
    )
