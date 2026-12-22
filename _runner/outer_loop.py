"""Outer loop driver: on_step_completed, cyclic retries, freeze/escalate & rollups."""

from __future__ import annotations

import contextlib
import importlib
import inspect
import json
import math
import os
import re
import sys
import time
from typing import Any

from .state import (
    SCOPE_DIGEST_MAX_CHARS,
    _bus,
    _db_write,
    _find_loaded_by_path,
    _json_loads,
    _mark_step_terminal,
    _read_config_value,
    _runtime_cfg_flag,
    is_coordinator_role,
    logger,
    resolve_effective_write_policy,
    resolve_role_profile,
    signal_board_event,
)
from .work_packet import (
    _clip,
    _create_step,
    _dep_step_ids,
    _deps_satisfied_compat,
    _load_depends_on_expr,
    _release_holder_claims,
    _step_fetch,
    _steps_in_scope,
    _update_step_packet,
)
from .worktrees_handback import collect_worktree_handback_files
from .spawn import spawn_step
from .wake_steer import cancel_resumption_retries, notify_owner_or_wake, wake_teammate
from .wait_member import wake_member

try:
    from .parallel_verify import (
        short_circuit_retry_decision as _default_short_circuit_retry_decision,
    )
except Exception:  # pragma: no cover - optional Pod B module
    _default_short_circuit_retry_decision = None


# ── Wave 28.9B: topology selection/planning + CriticalSteps telemetry ────────
TOPOLOGY_METRIC_KEYS = ("critical_steps", "total_steps", "parallel_speedup_factor")


def _topologies_module() -> Any:
    """Load ``_protocols.topologies`` (Wave 28.9A) canonically, cached in ``sys.modules``."""
    try:
        from .._protocols import topologies as _topo  # type: ignore[import-not-found]
        return _topo
    except Exception:
        pass
    try:
        from _protocols import topologies as _topo  # type: ignore[no-redef]
        return _topo
    except Exception:
        pass
    try:
        import importlib.util
        import sys
        from pathlib import Path

        path = (Path(__file__).resolve().parent.parent / "_protocols" / "topologies.py").resolve()
        loaded = _find_loaded_by_path(path)
        if loaded is not None:
            return loaded
        cached = sys.modules.get("_hermes_swarm_topologies_wiring")
        if cached is not None:
            return cached
        spec = importlib.util.spec_from_file_location("_hermes_swarm_topologies_wiring", path)
        if spec is None or spec.loader is None:
            return None
        mod = importlib.util.module_from_spec(spec)
        sys.modules["_hermes_swarm_topologies_wiring"] = mod
        spec.loader.exec_module(mod)
        return mod
    except Exception:
        return None


def _scope_goal_text(scope: dict) -> str:
    va = _json_loads(scope.get("vision_anchor_json"), {})
    if isinstance(va, dict):
        return str(va.get("goal") or "")
    return str(va or "")


def _step_dep_ids(step: dict) -> list[int]:
    raw = step.get("depends_on")
    if raw is None:
        raw = _load_depends_on_expr(step.get("depends_on_json"))
    return [int(d) for d in _dep_step_ids(raw) if int(d) > 0]


def _step_agent_weight(conn: Any, scope_id: str, step: dict) -> float:
    """Number of agent steps contributed by one DAG node (defaults to 1)."""
    packet = _json_loads(step.get("work_packet_json"), {})
    sources: list[Any] = [step, packet if isinstance(packet, dict) else {}]
    for src in sources:
        if not isinstance(src, dict):
            continue
        for key in ("step_count", "agent_steps", "steps_count", "turns"):
            try:
                val = float(src.get(key) or 0.0)
            except (TypeError, ValueError):
                val = 0.0
            if val > 0:
                return val
    child_session = str(step.get("child_session") or "").strip()
    if child_session:
        try:
            row = conn.execute(
                "SELECT turns FROM member_snapshots WHERE scope_id = ? AND child_session = ? LIMIT 1",
                (scope_id, child_session),
            ).fetchone()
            if row is not None:
                turns = float(row["turns"] if hasattr(row, "keys") else row[0] or 0.0)
                if turns > 0:
                    return turns
        except Exception:
            pass
    return 1.0


def _dag_shape_signals(steps: list[dict]) -> dict[str, Any]:
    ids = [int(s.get("step_id") or s.get("id") or 0) for s in steps]
    ids = [i for i in ids if i > 0]
    id_set = set(ids)
    deps: dict[int, list[int]] = {}
    for s in steps:
        sid = int(s.get("step_id") or s.get("id") or 0)
        if sid <= 0:
            continue
        deps[sid] = [d for d in _step_dep_ids(s) if d in id_set and d != sid]
    levels: dict[int, int] = {}

    def _level(sid: int, seen: set[int] | None = None) -> int:
        if sid in levels:
            return levels[sid]
        seen = seen or set()
        if sid in seen:
            return 1
        seen.add(sid)
        pred_levels = [_level(d, seen) for d in deps.get(sid, []) if d in id_set] or [0]
        levels[sid] = max(pred_levels) + 1
        return levels[sid]

    for sid in ids:
        _level(sid)
    width_by_level: dict[int, int] = {}
    for sid, lv in levels.items():
        width_by_level[lv] = width_by_level.get(lv, 0) + 1
    parallel_width = max(width_by_level.values()) if width_by_level else 0
    verification = any(
        str(s.get("role_profile") or s.get("role") or "").lower() in ("verifier", "critic", "auditor", "judge")
        or bool(s.get("requires_verdict"))
        for s in steps
    )
    chain = len(ids) > 1 and parallel_width == 1
    return {
        "task_count": len(ids),
        "parallel_width": parallel_width,
        "verification": bool(verification),
        "coupling": 1.0 if chain else 0.0,
    }


def select_scope_topology(conn: Any, scope: dict, steps: list[dict] | None = None, *, ctx: Any = None) -> dict[str, Any]:
    """Select the effective topology for *scope* from loop_spec/config/DAG shape."""
    topo = _topologies_module()
    if topo is None:
        return {"mode": "solo", "topology": "solo", "reason": "topology_module_unavailable", "explicit": False}
    steps = list(steps or [])
    lp = _json_loads(scope.get("loop_spec_json"), {})
    lp = lp if isinstance(lp, dict) else {}
    requested = ""
    raw_requested = str(lp.get("topology_requested") or "").strip()
    if raw_requested and topo.is_topology(raw_requested):
        requested = raw_requested
    if not requested:
        for key in ("topology", "selected_topology", "orchestration_mode", "mode"):
            raw = str(lp.get(key) or "").strip()
            if raw and topo.is_topology(raw):
                requested = raw
                break
    if not requested:
        try:
            lp_root = str(lp.get("project_root") or lp.get("cwd") or "").strip()
            if lp_root:
                from pathlib import Path as _Path

                yaml_path = _Path(lp_root) / ".swarm" / "project.yaml"
                if yaml_path.is_file():
                    for line in yaml_path.read_text(encoding="utf-8", errors="replace").splitlines():
                        stripped = line.strip()
                        if not stripped or stripped.startswith("#"):
                            continue
                        for key in ("orchestration_mode:", "topology:"):
                            if stripped.startswith(key):
                                val = stripped[len(key):].split("#", 1)[0].strip().strip("\"'")
                                if topo.is_topology(val):
                                    requested = val
                                    break
                        if requested:
                            break
        except Exception:
            pass
    if not requested:
        cfg_topo = str(_read_config_value(ctx, "default_topology", "orchestration_mode", default="auto") or "auto").strip()
        if topo.is_topology(cfg_topo):
            requested = cfg_topo
    explicit = requested if requested and topo.normalize_topology(requested, strict=False) != "auto" else "auto"
    if requested and topo.normalize_topology(requested, strict=False) == "auto":
        explicit = "auto"
    signals = _dag_shape_signals(steps)
    team_size = 1
    try:
        team_size = int(conn.execute("SELECT COUNT(*) FROM roster WHERE scope_id = ?", (scope.get("scope_id") or scope.get("root_swarm_id") or "",)).fetchone()[0] or 1)
    except Exception:
        team_size = 1
    res = topo.select_topology(
        _scope_goal_text(scope),
        explicit=explicit or "auto",
        task_count=int(signals["task_count"]),
        parallel_width=int(signals["parallel_width"]),
        coupling=float(signals["coupling"]),
        verification=bool(signals["verification"]),
        tiers=int(scope.get("depth") or 0),
        team_size=max(1, team_size),
    )
    out = dict(res) if isinstance(res, dict) else {"mode": "solo", "reason": "selection_failed"}
    out.setdefault("topology", out.get("mode") or "solo")
    out["requested"] = requested or "auto"
    return out


def build_scope_topology_plan(conn: Any, scope: dict, steps: list[dict] | None = None, *, ctx: Any = None, mode: str = "") -> dict[str, Any]:
    """Build the canonical execution plan for the scope's selected topology."""
    topo = _topologies_module()
    if topo is None:
        return {}
    selected = str(mode or "").strip()
    if not selected:
        selected = str(select_scope_topology(conn, scope, steps, ctx=ctx).get("mode") or "solo")
    selected = topo.coerce_topology(selected, default="solo")
    try:
        return dict(topo.build_execution_plan(selected, goal=_scope_goal_text(scope)) or {})
    except Exception:
        return {}


def scope_critical_telemetry(
    conn: Any,
    scope: dict,
    steps: list[dict] | None = None,
    *,
    mode: str = "",
) -> dict[str, Any]:
    """Compute ``CriticalSteps`` telemetry over the scope's actual step DAG."""
    topo = _topologies_module()
    steps = list(steps or [])
    nodes: list[dict[str, Any]] = []
    step_counts: dict[str, float] = {}
    scope_id = str(scope.get("scope_id") or scope.get("root_swarm_id") or "")
    for s in steps:
        sid = int(s.get("step_id") or s.get("id") or 0)
        if sid <= 0:
            continue
        nodes.append(
            {
                "id": str(sid),
                "role": str(s.get("role_profile") or s.get("role") or ""),
                "depends_on": [str(d) for d in _step_dep_ids(s)],
            }
        )
        step_counts[str(sid)] = _step_agent_weight(conn, scope_id, s)
    if topo is None:
        return {
            "mode": mode or "", "critical_steps": 0.0, "total_steps": 0.0,
            "parallel_speedup_factor": 0.0, "critical_path": [], "node_steps": {},
        }
    tele = dict(topo.compute_critical_telemetry({"nodes": nodes, "mode": mode}, step_counts=step_counts) or {})
    if mode:
        tele["mode"] = mode
    return tele


def _write_runtime_kv(conn: Any, scope_id: str, key: str, value: Any) -> None:
    setter = getattr(_bus, "runtime_kv_set", None)
    if callable(setter):
        setter(conn, scope_id, key, value)
        return
    val_json = json.dumps(value, ensure_ascii=False)
    now = time.time()
    _db_write(
        conn,
        lambda: conn.execute(
            "INSERT INTO runtime_kv(scope_id, key, value_json, updated_ts) VALUES(?, ?, ?, ?) "
            "ON CONFLICT(scope_id, key) DO UPDATE SET value_json=excluded.value_json, updated_ts=excluded.updated_ts",
            (scope_id, key, val_json, now),
        ),
    )


def record_topology_telemetry(conn: Any, scope: dict, steps: list[dict] | None = None, *, ctx: Any = None) -> dict[str, Any]:
    """Persist selected topology, canonical plan, and CriticalSteps metrics for a scope."""
    if not isinstance(scope, dict) or not scope:
        return {}
    scope_id = str(scope.get("scope_id") or scope.get("root_swarm_id") or "").strip()
    if not scope_id:
        return {}
    steps = list(steps or [])
    fresh_sc = None
    with contextlib.suppress(Exception):
        fresh_sc = _bus.scope_get(conn, scope_id)
    lp = _json_loads((fresh_sc or scope).get("loop_spec_json"), {})
    lp = dict(lp) if isinstance(lp, dict) else {}
    adm = lp.get("admission") if isinstance(lp.get("admission"), dict) else None
    if adm:
        # Phase B: when topology_gate's admission decision is present, record the real admitted
        # tier/steps/roots — never overwrite runtime_kv with a fictional 7-node pyramid.
        adm_mode = str(
            adm.get("launch_mode")
            or adm.get("mode")
            or lp.get("launch_mode")
            or lp.get("selected_topology")
            or lp.get("topology")
            or "primary_direct"
        ).strip()
        mode = adm_mode or "primary_direct"
        requested = str(lp.get("topology_requested") or mode)
        tele = scope_critical_telemetry(conn, scope, steps, mode=mode)
        real_nodes: list[dict[str, Any]] = []
        for s in steps:
            if not isinstance(s, dict):
                continue
            sid_n = int(s.get("step_id") or s.get("id") or 0)
            if sid_n <= 0:
                continue
            real_nodes.append(
                {
                    "id": str(sid_n),
                    "label": str(s.get("lane_key") or s.get("name") or f"step-{sid_n}"),
                    "role": str(s.get("role_profile") or s.get("role") or "worker"),
                    "depends_on": [str(d) for d in _step_dep_ids(s)],
                }
            )
        plan = {
            "mode": mode,
            "tier": str(adm.get("tier") or adm.get("admitted_tier") or ""),
            "admitted": True,
            "synthetic": False,
            "launch_mode": mode,
            "disjoint_write_roots": list(adm.get("disjoint_write_roots") or []),
            "nodes": real_nodes,
        }
        adm_reason = str(adm.get("reason") or f"admitted:{mode}")
        selection = {
            "mode": mode,
            "topology": mode,
            "requested": requested,
            "reason": adm_reason,
            "explicit": True,
            "admitted": True,
        }
    else:
        selection = select_scope_topology(conn, scope, steps, ctx=ctx)
        mode = str(selection.get("mode") or selection.get("topology") or "solo")
        plan = build_scope_topology_plan(conn, scope, steps, ctx=ctx, mode=mode)
        tele = scope_critical_telemetry(conn, scope, steps, mode=mode)
        requested = str(selection.get("requested") or mode)
    now = time.time()
    state = {
        "topology": mode,
        "mode": mode,
        "topology_mode": mode,
        "requested": requested,
        "reason": str(selection.get("reason") or ""),
        "explicit": bool(selection.get("explicit")),
        "plan": plan,
        "critical_steps": float(tele.get("critical_steps") or 0.0),
        "total_steps": float(tele.get("total_steps") or 0.0),
        "parallel_speedup_factor": float(tele.get("parallel_speedup_factor") or 0.0),
        "critical_path": list(tele.get("critical_path") or []),
        "node_steps": dict(tele.get("node_steps") or {}),
        "updated_ts": now,
    }
    # 1. runtime_kv: dedicated topology keys + merged OBS-09 scope_metrics.
    current = getattr(_bus, "runtime_kv_get", None)
    existing = {}
    if callable(current):
        try:
            existing = current(conn, scope_id, "scope_metrics", default={}) or {}
        except Exception:
            existing = {}
    metrics = dict(existing) if isinstance(existing, dict) else {}
    metrics.update(
        {
            "critical_steps": round(state["critical_steps"], 4),
            "total_steps": round(state["total_steps"], 4),
            "parallel_speedup_factor": round(state["parallel_speedup_factor"], 4),
            "topology": mode,
            "topology_reason": state["reason"],
            "updated_ts": now,
        }
    )
    with contextlib.suppress(Exception):
        _write_runtime_kv(conn, scope_id, "scope_metrics", metrics)
    with contextlib.suppress(Exception):
        _write_runtime_kv(conn, scope_id, "topology", mode)
    with contextlib.suppress(Exception):
        _write_runtime_kv(conn, scope_id, "topology_selection", {k: v for k, v in selection.items() if k != "plan"})
    with contextlib.suppress(Exception):
        _write_runtime_kv(conn, scope_id, "topology_plan", plan)
    with contextlib.suppress(Exception):
        _write_runtime_kv(conn, scope_id, "critical_telemetry", tele)
    with contextlib.suppress(Exception):
        _write_runtime_kv(conn, scope_id, "topology_state", state)
    # 2. Persist the effective topology on loop_spec so status/why/desktop read it directly.
    # Phase B: never clobber topology_gate's admission decision when loop_spec_json["admission"] is present;
    # CriticalSteps telemetry above is still recorded in runtime_kv.
    if not adm:
        patch_lp: dict[str, Any] = {}
        for key, val in (
            ("topology", mode),
            ("selected_topology", mode),
            ("topology_reason", state["reason"]),
            ("topology_requested", requested),
        ):
            if val and lp.get(key) != val:
                patch_lp[key] = val
        if patch_lp:
            patch_lp["topology_updated_ts"] = now
            patch_fn = getattr(_bus, "scope_patch_loop_spec", None)
            try:
                if callable(patch_fn):
                    patch_fn(conn, scope_id, patch_lp)
                else:
                    logger.warning(
                        "record_topology_telemetry skipped loop_spec patch (scope_patch_loop_spec unavailable) scope=%s",
                        scope_id,
                    )
            except Exception as exc:
                logger.warning("record_topology_telemetry loop_spec patch failed for scope=%s: %s", scope_id, exc)
    return state


def _with_topology_result(payload: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict) or not isinstance(state, dict) or not state:
        return payload
    out = dict(payload)
    out.setdefault("topology", state.get("topology"))
    out.setdefault("topology_reason", state.get("reason"))
    out.setdefault("critical_steps", state.get("critical_steps"))
    out.setdefault("total_steps", state.get("total_steps"))
    out.setdefault("parallel_speedup_factor", state.get("parallel_speedup_factor"))
    out.setdefault("critical_path", state.get("critical_path"))
    out.setdefault("topology_plan", state.get("plan"))
    out.setdefault("topology_telemetry", {
        "mode": state.get("topology"),
        "critical_steps": state.get("critical_steps"),
        "total_steps": state.get("total_steps"),
        "parallel_speedup_factor": state.get("parallel_speedup_factor"),
        "critical_path": state.get("critical_path"),
        "node_steps": state.get("node_steps"),
    })
    return out


def _has_verifier_for(conn: Any, scope_id: str, step_id: int, attempt: int) -> bool:
    rows = conn.execute(
        "SELECT step_id, role_profile, status, work_packet_json, depends_on_json FROM steps WHERE scope_id = ?",
        (scope_id,),
    ).fetchall()
    for r in rows:
        try:
            if not resolve_role_profile(str(r["role_profile"] or "")).can_judge:
                continue
        except Exception:
            if str(r["role_profile"] or "").strip().lower() not in ("verifier", "judge", "critic", "auditor"):
                continue
        if str(r["status"] or "").strip().lower() in ("skipped", "cancelled", "canceled"):
            continue
        pkt = _json_loads(r["work_packet_json"], {})
        if not isinstance(pkt, dict):
            pkt = {}
        v_step = int(pkt.get("verify_of_step") or pkt.get("target_step_id") or 0)
        v_att = int(pkt.get("verify_of_attempt") or 0)
        if v_step == int(step_id) and (v_att == 0 or v_att == int(attempt)):
            return True
        # Wave 30.1C: a planner-created verifier step depends on the builder step; count it as
        # the round's verifier even before spawn-time metadata (verify_of_step) is attached.
        if not v_step:
            deps = _load_depends_on_expr(r["depends_on_json"]) if "depends_on_json" in r.keys() else None
            if int(step_id) in [int(d) for d in _dep_step_ids(deps) if str(d).isdigit()]:
                return True
    return False


def _latest_verdict_for(conn: Any, scope_id: str, step_id: int, attempt: int) -> dict | None:
    row = conn.execute(
        "SELECT * FROM artifacts WHERE scope_id = ? AND step_id = ? AND attempt = ? AND type = 'verdict' ORDER BY id DESC LIMIT 1",
        (scope_id, int(step_id), int(attempt)),
    ).fetchone()
    return dict(row) if row is not None else None


def _compile_scope_digest(conn: Any, scope: dict, steps: list[dict]) -> str:
    deliverables = [s for s in steps if not is_coordinator_role(str(s.get("role_profile") or ""))]
    pool = deliverables if deliverables else steps
    done = sum(1 for s in pool if s.get("status") == "done")
    skipped = [s.get("name") or s.get("step_id") for s in pool if s.get("status") == "skipped"]
    total = len(pool)
    failed = [s.get("name") or s.get("step_id") for s in pool if s.get("status") in ("failed", "blocked", "waiting")]
    goal = _clip(str(_json_loads(scope.get("vision_anchor_json"), {}).get("goal") or ""), 600)
    parts = [f"Completed {done}/{total} tasks" + (f" ({len(skipped)} skipped)." if skipped else ".")]
    if goal:
        parts.append(f"Goal: {goal}")
    if failed:
        parts.append(f"Needs attention: {', '.join(str(x) for x in failed[:12])}")
    scope_id = str(scope.get("scope_id") or "")
    if scope_id:
        try:
            verdict_rows = conn.execute(
                "SELECT name, meta_json, body FROM artifacts WHERE scope_id = ? AND type = 'verdict' ORDER BY id DESC LIMIT 12",
                (scope_id,),
            ).fetchall()
            if verdict_rows:
                # SB-01: exact canonical verdict enum (never substring match "PASS" in "NOT_PASSED").
                pass_n = sum(
                    1
                    for r in verdict_rows
                    if str(_json_loads(r["meta_json"], {}).get("verdict") or "").strip().upper() == "PASS"
                )
                parts.append(f"Verifications recorded: {pass_n}/{len(verdict_rows)} passed.")
            att_rows = conn.execute(
                "SELECT name, type, uri, sha256 FROM artifacts WHERE scope_id = ? "
                "AND type IN ('image', 'screenshot', 'visual_diff', 'file', 'diff', 'report', 'log') "
                "ORDER BY id DESC LIMIT 24",
                (scope_id,),
            ).fetchall()
            if att_rows:
                seen_keys: set[str] = set()
                labels: list[str] = []
                for r in att_rows:
                    raw_n = str(r["name"] or r["uri"] or r["type"] or "")
                    clean_n = raw_n.split("#", 1)[0].strip() if "#" in raw_n else raw_n.strip()
                    sha = str(r["sha256"] or "").strip().lower()
                    stem = os.path.splitext(os.path.basename(clean_n))[0].lower()
                    dedup_key = f"sha:{sha}:{stem}" if (sha and stem) else (f"name:{clean_n.lower()}" if clean_n else "")
                    if dedup_key and dedup_key in seen_keys:
                        continue
                    if dedup_key:
                        seen_keys.add(dedup_key)
                    if clean_n:
                        labels.append(clean_n)
                    if len(labels) >= 12:
                        break
                if labels:
                    parts.append("Shared deliverables: " + ", ".join(labels))
        except Exception:
            pass
    return _clip(" ".join(parts), SCOPE_DIGEST_MAX_CHARS)


def _notify_parent(ctx: Any, scope: dict, text: str) -> None:
    scope_id = str(scope.get("scope_id") or "")
    if _scope_user_stopped(None, scope, scope_id) or _scope_suspended(None, scope, scope_id):
        return
    route_key = str(_json_loads(scope.get("loop_spec_json"), {}).get("owner_route_key") or "").strip()
    target_key = route_key or str(scope.get("owner_session") or "")
    if not text.startswith(("[System note:", "[swarm-notice ", "<!-- swarm ")):
        text = f"[System note: swarm scope={scope_id}]\n{text}".strip()
    if ctx is not None and hasattr(ctx, "inject_message") and target_key:
        with contextlib.suppress(Exception):
            ctx.inject_message(text, session_key=target_key)


def _has_delta_for(conn: Any, scope_id: str, step_id: int, attempt: int) -> bool:
    row = conn.execute(
        "SELECT 1 FROM artifacts WHERE scope_id = ? AND step_id = ? AND attempt = ? AND type = 'delta' LIMIT 1",
        (scope_id, int(step_id), int(attempt)),
    ).fetchone()
    return row is not None


def _has_open_escalation(step: dict) -> bool:
    esc = _json_loads(step.get("escalation_json"), {})
    return isinstance(esc, dict) and esc.get("state") == "open"


def _crashed_verifier_count(conn: Any, scope_id: str, target_step_id: int, target_attempt: int) -> int:
    rows = conn.execute(
        "SELECT work_packet_json FROM steps WHERE scope_id = ? AND role_profile = 'verifier' AND status = 'skipped'",
        (scope_id,),
    ).fetchall()
    count = 0
    for r in rows:
        pkt = _json_loads(r["work_packet_json"], {})
        tid = int(pkt.get("verify_of_step") or pkt.get("target_step_id") or 0)
        tatt = int(pkt.get("verify_of_attempt") or 1)
        if tid == int(target_step_id) and tatt == int(target_attempt):
            count += 1
    return count


def _freeze_wake_target(conn: Any, scope: dict, step: dict, retry_res: dict) -> tuple[str, str]:
    """Resolve ``(session, audience)`` to wake for a freeze in a scope that has no parent.

    P5 keeps ``@coordinator`` and its workers *inside the root scope*, so the parent-scope
    lookup above finds nobody and the wake used to fall through to the Primary - which is
    asleep and cannot answer a worker's freeze. ``_bus.steps.step_retry_or_freeze`` already
    routed that ask to the live rank-2 authority, so the wake follows the same route: the
    in-scope coordinator/lead when one exists, and the Primary only when the frozen step
    *is* the coordinator's own work or no coordinator/lead is left.
    """
    owner_sid = str(scope.get("owner_session") or "")
    rr = retry_res if isinstance(retry_res, dict) else {}
    holder = str(rr.get("holder") or "").strip()
    audience = str(rr.get("audience") or "").strip().lower()
    if audience in ("coordinator", "lead") and holder and holder not in ("owner", "primary", owner_sid):
        return holder, audience
    if audience == "primary":
        return (holder if holder and holder not in ("owner", "primary") else owner_sid), "primary"
    scope_id = str(scope.get("scope_id") or "")
    frozen_by = str(step.get("child_session") or "")
    belongs_fn = getattr(_bus, "_frozen_step_belongs_to_coordinator", None)
    if callable(belongs_fn):
        with contextlib.suppress(Exception):
            if belongs_fn(conn, scope_id, frozen_by):
                return owner_sid, "primary"
    coord: tuple[str, str] = ("", "")
    live_coord_fn = getattr(_bus, "_live_scope_coordinator", None)
    if callable(live_coord_fn):
        with contextlib.suppress(Exception):
            coord = live_coord_fn(conn, scope_id, exclude=(frozen_by,), owners=(owner_sid,))
    if coord and coord[0]:
        return str(coord[0]), (str(coord[1] or "coordinator").lower() or "coordinator")
    return owner_sid, "primary"


def _escalate_freeze(
    ctx: Any,
    conn: Any,
    scope: dict,
    step_id: int,
    attempt: int,
    max_attempts: int,
    reason: str,
    retry_res: dict,
) -> dict:
    scope_id = str(scope["scope_id"])
    if _scope_user_stopped(conn, scope, scope_id):
        return {
            "ok": True,
            "action": "noop",
            "reason": "scope_stopped_by_user",
            "scope_id": scope_id,
            "step_id": int(step_id),
        }
    if _scope_suspended(conn, scope, scope_id):
        return {
            "ok": True,
            "action": "noop",
            "reason": "scope_paused",
            "scope_id": scope_id,
            "step_id": int(step_id),
        }
    root_swarm_id = str(scope.get("root_swarm_id") or scope_id)
    parent_scope_id = scope.get("parent_scope_id")
    st_row = _step_fetch(conn, scope_id, step_id) or {}
    step_label = str(st_row.get("lane_key") or st_row.get("name") or f"task-{step_id}")
    freeze_msg = (
        f"@{step_label} froze after {attempt}/{max_attempts} attempts: {_clip(reason, 1000)}. "
        f"Primary can reset/retry via hive_scope(action='step_control', scope_id='{scope_id}', "
        f"step_id={int(step_id)}, op='reset_attempts') or raise/clear limits via "
        f"hive_scope(action='set_limits', scope_id='{scope_id}', max_attempts=0)."
    )
    if parent_scope_id:
        p_sid = str(parent_scope_id)
        parent_scope = _bus.scope_get(conn, p_sid)
        coord_parent = conn.execute(
            "SELECT child_session FROM roster WHERE scope_id = ? "
            "AND LOWER(role_profile) IN ('coordinator', 'lead') AND state != 'retired' "
            "ORDER BY (state IN ('active','standby','waiting')) DESC, started_ts DESC LIMIT 1",
            (p_sid,),
        ).fetchone()
        parent_target = str(coord_parent["child_session"]) if coord_parent is not None else str((parent_scope or {}).get("owner_session") or "")
        _bus.post_msg(
            conn,
            p_sid,
            sender_session=scope.get("owner_session") or scope_id,
            sender_name=scope_id,
            kind="need_decision",
            body=freeze_msg,
            to_session=parent_target or None,
            audience="coordinator",
        )
        if parent_target:
            notify_owner_or_wake(
                conn,
                root_swarm_id,
                p_sid,
                parent_target,
                freeze_msg,
                ctx=ctx,
                audience="coordinator",
                by_session=str(scope.get("owner_session") or scope_id),
            )
    owner_sid = str(scope.get("owner_session") or "")
    if parent_scope_id:
        wake_sid, aud = owner_sid, "coordinator"
    else:
        # Root-scope P5 shape: the coordinator/lead lives *inside* this scope, so the freeze
        # wake must reach it instead of the (usually asleep) Primary.
        wake_sid, aud = _freeze_wake_target(conn, scope, st_row, retry_res)
    notify_owner_or_wake(
        conn,
        root_swarm_id,
        scope_id,
        wake_sid,
        freeze_msg,
        ctx=ctx,
        audience=aud,
        by_session=f"step:{step_id}",
    )
    return {
        "ok": True,
        "action": "frozen_escalated",
        "scope_id": scope_id,
        "step_id": int(step_id),
        "retry": retry_res,
    }


def _retire_member_preserving_waiting(conn: Any, scope_id: str, child_session: str, summary: str = "") -> None:
    """Retire a prior attempt's member without marking waiting steps as failed."""
    if not child_session:
        return
    retire_fn = getattr(_bus, "roster_retire", None)
    if callable(retire_fn):
        try:
            sig = inspect.signature(retire_fn)
            kw: dict[str, Any] = {}
            if "fail_waiting" in sig.parameters:
                kw["fail_waiting"] = False
            if "summary" in sig.parameters:
                kw["summary"] = summary
            elif "reason" in sig.parameters:
                kw["reason"] = summary
            retire_fn(conn, scope_id, child_session, **kw)
            return
        except Exception as exc:
            logger.debug("bus.roster_retire fallback: %s", exc)
    now = time.time()
    def _do_retire_fb() -> None:
        conn.execute(
            "UPDATE roster SET state = 'retired', stopped_ts = COALESCE(stopped_ts, ?), last_seen_ts = ? "
            "WHERE scope_id = ? AND child_session = ? AND state != 'retired'",
            (now, now, scope_id, child_session),
        )
        conn.execute(
            "DELETE FROM claims WHERE scope_id = ? AND holder_session = ?",
            (scope_id, child_session),
        )
    _db_write(conn, _do_retire_fb)


def _is_member_budget_error(spawn_res: Any) -> bool:
    """True when a spawn failure was caused by a member cap / budget exhaustion."""
    if not isinstance(spawn_res, dict) or spawn_res.get("ok") is not False:
        return False
    bud = spawn_res.get("budget")
    if isinstance(bud, dict) and bud.get("ok") is False:
        return True
    err = str(spawn_res.get("error") or "").lower()
    return ("member budget" in err) or ("max_members" in err) or ("tree_cap" in err)


def _record_last_spawn_error(conn: Any, scope_id: str, step_id: int, error: str) -> None:
    """Persist ``last_spawn_error`` on both step packet and scope loop_spec for diagnostics."""
    err_txt = str(error or "").strip()[:400]
    if not err_txt or conn is None or not scope_id:
        return
    now_ts = time.time()
    if int(step_id or 0) > 0:
        with contextlib.suppress(Exception):
            _update_step_packet(
                conn,
                scope_id,
                int(step_id),
                {"last_spawn_error": err_txt, "last_spawn_error_ts": now_ts},
            )
    patch_fn = getattr(_bus, "scope_patch_loop_spec", None)
    if callable(patch_fn):
        with contextlib.suppress(Exception):
            patch_fn(
                conn,
                scope_id,
                {
                    "last_spawn_error": err_txt,
                    "last_spawn_error_step_id": int(step_id or 0),
                    "last_spawn_error_ts": now_ts,
                },
            )


def _auto_retire_settled_waiting_seats(
    conn: Any,
    scope_id: str,
    *,
    exclude_sessions: Any = (),
    max_retire: int = 0,
    target_state: str = "retired",
    preserve_warm_judges: bool = False,
) -> list[str]:
    """Auto-retire ``waiting`` non-coordinator seats whose work is fully settled and unescalated.

    Defaults to ``target_state='retired'`` for member-cap recovery. Wave transitions and step
    completions pass ``target_state='dormant', preserve_warm_judges=True`` so settled builders
    stop inflating ``tree_live`` while remaining revivable via ``roster_try_wake`` and keeping
    the warmest judge seat ready for reuse.
    """
    if conn is None or not scope_id:
        return []
    eff_target = str(target_state or "retired").strip().lower()
    if eff_target not in ("retired", "dormant"):
        eff_target = "retired"
    excluded = {str(s).strip() for s in (exclude_sessions or ()) if str(s or "").strip()}
    try:
        rows = conn.execute(
            "SELECT child_session, role_name, role_profile, state, COALESCE(pending_wake, 0) AS pw, last_seen_ts, started_ts "
            "FROM roster WHERE scope_id = ? AND state = 'waiting' ORDER BY COALESCE(last_seen_ts, 0) ASC, started_ts ASC",
            (scope_id,),
        ).fetchall()
    except Exception:
        return []
    if not rows:
        return []
    warm_judge_cs = ""
    if preserve_warm_judges:
        with contextlib.suppress(Exception):
            j_rows = conn.execute(
                "SELECT child_session, role_profile FROM roster "
                "WHERE scope_id = ? AND state != 'retired' "
                "ORDER BY COALESCE(last_seen_ts, 0) DESC, started_ts DESC",
                (scope_id,),
            ).fetchall()
            for jr in j_rows:
                j_cs = str(jr["child_session"] or "").strip()
                j_rp = str(jr["role_profile"] or "").strip().lower()
                if j_cs and resolve_role_profile(j_rp).can_judge:
                    warm_judge_cs = j_cs
                    break
    retired: list[str] = []
    ordered = sorted(
        rows,
        key=lambda r: (
            1 if resolve_role_profile(str(r["role_profile"] or "")).can_judge else 0,
            float(r["last_seen_ts"] or 0.0),
        ),
    )
    _terminal_statuses = {"done", "skipped", "cancelled", "canceled", "failed"}
    for r in ordered:
        cs = str(r["child_session"] or "").strip()
        rp = str(r["role_profile"] or "").strip().lower()
        if not cs or cs in excluded or cs.startswith(("spawning:", "pending-")):
            continue
        if is_coordinator_role(rp) or rp in ("coordinator", "lead"):
            continue
        if warm_judge_cs and cs == warm_judge_cs:
            continue
        if int(r["pw"] or 0) > 0:
            continue
        try:
            st_rows = conn.execute(
                "SELECT step_id, status, escalation_json, work_packet_json FROM steps "
                "WHERE scope_id = ? AND child_session = ?",
                (scope_id, cs),
            ).fetchall()
        except Exception:
            continue
        if not st_rows:
            continue
        has_terminal = False
        has_open_or_esc = False
        for sr in st_rows:
            st_s = str(sr["status"] or "").strip().lower()
            if st_s in _terminal_statuses:
                has_terminal = True
            else:
                has_open_or_esc = True
                break
            esc = _json_loads(sr["escalation_json"], {})
            if isinstance(esc, dict) and (esc.get("state") == "open" or esc.get("frozen")):
                has_open_or_esc = True
                break
            pkt = _json_loads(sr["work_packet_json"], {})
            if isinstance(pkt, dict) and pkt.get("frozen"):
                has_open_or_esc = True
                break
        if not has_terminal or has_open_or_esc:
            continue
        with contextlib.suppress(Exception):
            unresolved_msg = conn.execute(
                "SELECT 1 FROM messages WHERE scope_id = ? AND resolved_ts IS NULL "
                "AND kind IN ('need_decision', 'blocker') AND (to_session = ? OR sender_session = ?) LIMIT 1",
                (scope_id, cs, cs),
            ).fetchone()
            if unresolved_msg is not None:
                continue
        if eff_target == "dormant":
            now_ts = time.time()

            def _mark_dormant(_cs: str = cs, _now: float = now_ts) -> None:
                conn.execute(
                    "UPDATE roster SET state = 'dormant', pending_wake = 0, "
                    "stopped_ts = COALESCE(stopped_ts, ?), last_seen_ts = ? "
                    "WHERE scope_id = ? AND child_session = ? AND state = 'waiting'",
                    (_now, _now, scope_id, _cs),
                )
                conn.execute(
                    "DELETE FROM claims WHERE scope_id = ? AND holder_session = ?",
                    (scope_id, _cs),
                )

            _db_write(conn, _mark_dormant)
        else:
            _retire_member_preserving_waiting(
                conn,
                scope_id,
                cs,
                summary="auto-retired settled waiting seat for member cap",
            )
        retired.append(cs)
        if max_retire > 0 and len(retired) >= max_retire:
            break
    return retired


def _spawn_step_with_auto_retire(
    ctx: Any,
    conn: Any,
    scope_id: str,
    step_id: int,
    *,
    exclude_sessions: Any = (),
) -> dict[str, Any]:
    """Spawn a step, auto-retiring settled ``waiting`` seats once on member-cap denial, and persist errors."""
    try:
        res = spawn_step(ctx, conn, scope_id, int(step_id))
    except Exception as exc:
        logger.debug("spawn_step raised (%s / #%s): %s", scope_id, step_id, exc)
        res = {"ok": False, "error": str(exc)}
    if isinstance(res, dict) and res.get("ok") is False and _is_member_budget_error(res):
        retired = _auto_retire_settled_waiting_seats(conn, scope_id, exclude_sessions=exclude_sessions)
        if retired:
            try:
                res = spawn_step(ctx, conn, scope_id, int(step_id))
            except Exception as exc:
                logger.debug("spawn_step retry raised (%s / #%s): %s", scope_id, step_id, exc)
                res = {"ok": False, "error": str(exc)}
            if isinstance(res, dict):
                res.setdefault("auto_retired_sessions", retired)
    if isinstance(res, dict) and res.get("ok") is False:
        _record_last_spawn_error(conn, scope_id, int(step_id), str(res.get("error") or "spawn failed"))
    return res if isinstance(res, dict) else {"ok": False, "error": "spawn returned invalid payload"}


def _find_reusable_judge_member(
    conn: Any,
    scope_id: str,
    *,
    exclude_sessions: Any = (),
) -> dict[str, Any] | None:
    """Return any non-retired ``can_judge`` roster seat for warm verifier reuse."""
    if conn is None or not scope_id:
        return None
    excluded = {str(s).strip() for s in (exclude_sessions or ()) if str(s or "").strip()}
    try:
        rows = conn.execute(
            "SELECT role_name, role_profile, child_session, state, started_ts FROM roster "
            "WHERE scope_id = ? AND state != 'retired' "
            "ORDER BY (state IN ('waiting','standby','idle','sleeping','active')) DESC, "
            "(LOWER(role_profile) = 'verifier') DESC, started_ts ASC",
            (scope_id,),
        ).fetchall()
    except Exception:
        return None
    for r in rows:
        cs = str(r["child_session"] or "").strip()
        if cs in excluded:
            continue
        rp = str(r["role_profile"] or "").strip()
        if not resolve_role_profile(rp).can_judge:
            continue
        if str(r["role_name"] or "").strip():
            return dict(r)
    return None


def _scope_needs_refinery(conn: Any, scope_id: str) -> bool:
    """Only run refinery if >=2 mutators used worktrees or edited overlapping files."""
    fn = getattr(_bus, "scope_needs_refinery", None)
    if not callable(fn):
        return False
    with contextlib.suppress(Exception):
        return bool(fn(conn, scope_id))
    return False


def _primary_turn_fn(ctx: Any) -> Any:
    """Feature-detect a bounded read-only Primary turn on the host (``None`` -> prior context only)."""
    candidates = (getattr(ctx, a, None) for a in ("headless_primary_turn", "run_primary_turn", "ask_primary"))
    return next((fn for fn in candidates if callable(fn)), None)


def _primary_busy(ctx: Any, scope: dict) -> bool:
    """True when the Primary already holds an active turn, so a headless turn must not race it."""
    owner = str(scope.get("owner_session") or "")
    probe, flag = getattr(ctx, "is_session_streaming", None), getattr(ctx, "primary_turn_active", None)
    with contextlib.suppress(Exception):
        if callable(probe) and owner:
            return bool(probe(owner))
        if callable(flag):
            return bool(flag())
    return flag if isinstance(flag, bool) else False


def _retry_or_freeze_coder(
    ctx: Any,
    conn: Any,
    scope: dict,
    target_step_id: int,
    reason: str,
    *,
    failure_delta: str,
    attempt_hint: int = 1,
    allow_reshape: bool = True,
    retry_brief: dict[str, Any] | None = None,
) -> dict:
    scope_id = str(scope["scope_id"])
    if _scope_user_stopped(conn, scope, scope_id):
        return {
            "ok": True,
            "action": "noop",
            "reason": "scope_stopped_by_user",
            "scope_id": scope_id,
            "step_id": int(target_step_id),
        }
    if _scope_suspended(conn, scope, scope_id):
        return {
            "ok": True,
            "action": "noop",
            "reason": "scope_paused",
            "scope_id": scope_id,
            "step_id": int(target_step_id),
        }
    root_swarm_id = str(scope.get("root_swarm_id") or scope_id)
    cur_step = _step_fetch(conn, scope_id, target_step_id)
    # Reshape before attempt 2: a first attempt that died on a ceiling (timeout, context window,
    # loop entropy) is not fixed by the identical prompt — split it along the file scope it
    # already declares and let the smaller chain finish instead.
    reshape_fn = getattr(_bus, "reshape_failed_step", None)
    if allow_reshape and callable(reshape_fn) and int((cur_step or {}).get("attempt") or 1) == 1:
        reshape: dict = {}
        with contextlib.suppress(Exception):
            reshape = reshape_fn(conn, scope_id, int(target_step_id), reason=reason,
                                 actor_session=str(scope.get("owner_session") or ""))
        head = int((reshape.get("created_step_ids") or [0])[0] or 0) if reshape.get("reshaped") else 0
        if head:
            return {"ok": True, "action": "reshaped_step", "scope_id": scope_id,
                    "step_id": int(target_step_id), "failure_kind": str(reshape.get("failure_kind") or ""),
                    "created_step_ids": list(reshape.get("created_step_ids") or []),
                    "spawn": spawn_step(ctx, conn, scope_id, head)}
    prev_holder = str((cur_step or {}).get("child_session") or "").strip()
    prev_member = _bus.member_row(conn, scope_id, prev_holder) if prev_holder else None
    retry_res = _bus.step_retry_or_freeze(conn, scope_id, target_step_id, reason)
    frozen = bool(
        retry_res.get("action") == "freeze"
        or retry_res.get("frozen")
        or retry_res.get("escalated")
        or retry_res.get("status") == "waiting"
    )
    if not frozen:
        _release_holder_claims(conn, scope_id, f"step:{int(target_step_id)}")
        packet_patch: dict[str, Any] = {"failure_delta": failure_delta}
        if isinstance(retry_brief, dict):
            packet_patch.update(
                {
                    "retry_brief": retry_brief.get("retry_brief") or failure_delta,
                    "failed_checks": retry_brief.get("failed_checks") or [],
                    "falsifier": retry_brief.get("falsifier") or "",
                }
            )
        _update_step_packet(conn, scope_id, int(target_step_id), packet_patch)
        # Prefer waking the SAME persistent teammate in-place with failure_delta when resumable
        is_resumable = bool(
            prev_member is not None
            and str(prev_member.get("state") or "") != "retired"
            and int(prev_member.get("ephemeral") or 0) == 0
            and (prev_member.get("subagent_id") or prev_member.get("goal") or prev_member.get("endpoint"))
        )
        if is_resumable:
            next_att = int(retry_res.get("attempt") or 2)
            conv_note = (
                f"\n[Review pass #{next_att}: fix only the reported blocking defects "
                "and re-run affected checks.]"
                if next_att >= 2
                else ""
            )
            wres = wake_teammate(
                root_swarm_id,
                scope_id,
                prev_holder,
                f"[Retry Attempt {next_att}] {failure_delta}{conv_note}",
                ctx=ctx,
                conn=conn,
                by_session=str(scope.get("owner_session") or ""),
                reason="retry",
                step_id=int(target_step_id),
                bypass_breaker=True,
            )
            if wres.get("ok"):
                return {
                    "ok": True,
                    "action": "retried_coder",
                    "scope_id": scope_id,
                    "step_id": int(target_step_id),
                    "retry": retry_res,
                    "wake": wres,
                    **({"review_pass": next_att, "convergence_advisory": True} if next_att >= 2 else {}),
                    **({"retry_brief": retry_brief} if isinstance(retry_brief, dict) else {}),
                }
        if prev_holder:
            _release_holder_claims(conn, scope_id, prev_holder)
            if prev_member and str(prev_member.get("state") or "") != "retired":
                _retire_member_preserving_waiting(conn, scope_id, prev_holder, summary="retired before retry")
        clear_fn = getattr(_bus, "step_clear_assignee", None)
        if callable(clear_fn):
            clear_fn(conn, scope_id, int(target_step_id))
        else:
            _db_write(
                conn,
                lambda: conn.execute(
                    "UPDATE steps SET child_session = NULL, subagent_id = NULL WHERE scope_id = ? AND step_id = ?",
                    (scope_id, int(target_step_id)),
                ),
            )
        spawn_res = spawn_step(ctx, conn, scope_id, int(target_step_id))
        return {
            "ok": True,
            "action": "retried_coder",
            "scope_id": scope_id,
            "step_id": int(target_step_id),
            "retry": retry_res,
            "spawn": spawn_res,
            **({"retry_brief": retry_brief} if isinstance(retry_brief, dict) else {}),
        }
    max_attempts = int(retry_res.get("max_attempts") or 2)
    att = int(retry_res.get("attempt") or attempt_hint)
    return _escalate_freeze(ctx, conn, scope, target_step_id, att, max_attempts, reason, retry_res)


# ---------------------------------------------------------------------------
# Wave 29.3 — mid-flight promotion safety net for needs_coordinator=False
# ---------------------------------------------------------------------------
_BLOCKER_DECOMPOSITION_RE = re.compile(
    r"decompos|architect|repartition|cross[- ]slice|contract[- ]conflict|merge[- ]conflict|"
    r"too large|split (?:into|the)|multi[- ]?(?:subsystem|service|workstream)|replan|re-?architecture",
    re.I,
)


def _scope_loop_spec(scope: dict) -> dict[str, Any]:
    lp = _json_loads((scope or {}).get("loop_spec_json"), {})
    return lp if isinstance(lp, dict) else {}


def _scope_is_primary_direct(scope: dict) -> bool:
    """True when Primary launched this scope as a Lean Direct Graph (needs_coordinator=False)."""
    lp = _scope_loop_spec(scope)
    if lp.get("needs_coordinator") is False:
        return True
    return str(lp.get("launch_mode") or "").strip().lower() == "primary_direct" and lp.get("needs_coordinator") is not True


def _promotion_already_done(conn: Any, scope: dict) -> bool:
    lp = _scope_loop_spec(scope)
    if isinstance(lp.get("promotion"), dict) and lp["promotion"].get("coordinator_step_id"):
        return True
    getter = getattr(_bus, "runtime_kv_get", None)
    if callable(getter):
        with contextlib.suppress(Exception):
            val = getter(conn, str(scope.get("scope_id") or ""), "promotion_to_coordinator", default=None)
            if isinstance(val, dict) and val.get("coordinator_step_id"):
                return True
    return False


def _scope_brain_dir(project_root: str, scope_id: str = "") -> str:
    """Resolve brain directory via ``_brain.layout.brain_dir`` (external state default for clean repos)."""
    root = str(project_root or "").strip()
    if not root:
        return ""
    layout_mod = None
    pkg = (__package__ or "").rpartition(".")[0]
    for dotted in ([f"{pkg}._brain.layout"] if pkg else []) + ["_brain.layout"]:
        try:
            layout_mod = importlib.import_module(dotted)
            break
        except Exception:
            layout_mod = None
    fn = getattr(layout_mod, "brain_dir", None) if layout_mod is not None else None
    if callable(fn):
        try:
            return str(fn(root, scope_id=str(scope_id or "").strip() or None))
        except TypeError:
            with contextlib.suppress(Exception):
                return str(fn(root))
        except Exception:
            pass
    return os.path.join(root, ".swarm", "brain")


def _scope_coordinator_dir(scope_id: str, bdir: str = "") -> str:
    """Resolve the Tier-2 coordinator desk via ``_brain.layout.coordinator_dir``."""
    sid = str(scope_id or "").strip()
    if sid:
        pkg = (__package__ or "").rpartition(".")[0]
        for dotted in ([f"{pkg}._brain.layout"] if pkg else []) + ["hermes_swarm._brain.layout", "plugin._brain.layout", "_brain.layout"]:
            try:
                layout_mod = importlib.import_module(dotted)
                fn = getattr(layout_mod, "coordinator_dir", None)
                if callable(fn):
                    return str(fn(None, sid))
            except Exception:
                continue
    return os.path.join(bdir, "missions", sid, "coordinator") if (bdir and sid) else ""


def _promotion_notes(
    conn: Any,
    scope: dict,
    scope_id: str,
    steps: list[dict[str, Any]],
    *,
    trigger: str,
    reason: str,
    blocker_text: str,
    step_id: int,
) -> str:
    project_root = str(_baton_project_root(scope, steps) or "").strip()
    goal = _scope_goal_text(scope)
    step_lines: list[str] = []
    for st in steps:
        sid = int(st.get("step_id") or 0)
        label = st.get("lane_key") or st.get("name") or f"step-{sid}"
        step_lines.append(
            f"- #{sid} {label} [{st.get('role_profile') or 'coder'}] status={st.get('status')} attempt={st.get('attempt')}"
        )
    notes = "\n".join(
        [
            "# Promotion NOTES — Primary direct graph escalated to @coordinator",
            "",
            f"scope_id: {scope_id}",
            f"trigger: {trigger}",
            f"step_id: {int(step_id or 0)}",
            f"goal: {goal}",
            "",
            "## Blocker state",
            (blocker_text or reason or "(blocker reason unavailable)").strip()[:4000],
            "",
            "## Reason",
            str(reason or "").strip()[:2000],
            "",
            "## Current DAG",
            *(step_lines or ["- (no steps)"]),
            "",
            "## Coordinator instructions",
            "- Re-plan the remaining work, divide coupled slices into clear owned steps, and resolve the blocker.",
            "- Preserve any already-verified builder work; spawn or reassign specialists as needed.",
            "- Automatic orchestration continues driving routine step handoffs once the plan is stable.",
            "",
        ]
    )
    if not project_root or not os.path.isdir(project_root):
        return ""
    bdir = _scope_brain_dir(project_root, scope_id)
    coord_dir = _scope_coordinator_dir(scope_id, bdir)
    mission_path = os.path.join(coord_dir, "NOTES.md") if coord_dir else os.path.join(bdir, "NOTES.md")
    try:
        os.makedirs(os.path.dirname(mission_path), exist_ok=True)
        with open(mission_path, "w", encoding="utf-8") as fh:
            fh.write(notes)
    except Exception as exc:
        logger.debug("promotion NOTES.md write failed (%s): %s", scope_id, exc)
        return ""
    with contextlib.suppress(Exception):
        root_notes = os.path.join(bdir, "NOTES.md")
        os.makedirs(os.path.dirname(root_notes), exist_ok=True)
        with open(root_notes, "w", encoding="utf-8") as fh:
            fh.write(notes)
    with contextlib.suppress(Exception):
        art_fn = getattr(_bus, "artifact_add", None)
        if callable(art_fn):
            art_fn(
                conn,
                scope_id,
                "primary",
                "promotion-notes.md",
                "report",
                notes[:20000],
                meta={"kind": "promotion_notes", "trigger": trigger, "step_id": int(step_id or 0)},
            )
    return mission_path


_TIER1_PROMOTION_TRIGGERS = frozenset(
    {
        "cross_slice_merge_conflict",
        "blocker_message",
        "blocked_step",
        "multi_subsystem_friction",
        "multi_subsystem_expansion",
        "scope_expansion",
        "subsystem_expansion",
        "decomposition_needed",
        "structural_blocker",
    }
)


def promote_primary_led_scope(
    ctx: Any,
    conn: Any,
    scope: dict,
    *,
    trigger: str,
    reason: str,
    blocker_text: str = "",
    step_id: int = 0,
) -> dict[str, Any] | None:
    """Promote a needs_coordinator=False scope mid-flight: spawn @coordinator with NOTES.md/state."""
    scope_id = str((scope or {}).get("scope_id") or (scope or {}).get("root_swarm_id") or "").strip()
    if not scope_id:
        return None
    scope = _bus.scope_get(conn, scope_id) or scope
    if _scope_user_stopped(conn, scope, scope_id) or _scope_suspended(conn, scope, scope_id):
        return None
    if not _scope_is_primary_direct(scope):
        return None
    if _promotion_already_done(conn, scope):
        return None
    if _baton_has_live_coordinator(conn, scope_id):
        return None
    # v0.31.0 Wave 1A: suppress silent Tier-1 promotion on routine single-maker failures
    # (e.g. verifier_failed_twice), while allowing promotion when the trigger indicates
    # genuine multi-subsystem friction/expansion, a structural blocker, or operator opt-in.
    lp_guard = _scope_loop_spec(scope)
    admission = lp_guard.get("admission") if isinstance(lp_guard.get("admission"), dict) else {}
    tier_val = str(admission.get("tier") or "").strip().lower()
    operator_ok = bool(
        lp_guard.get("operator_opt_in")
        or lp_guard.get("allow_coordinator")
        or lp_guard.get("coordinator_opt_in")
    )
    trig_low = str(trigger or "").strip().lower()
    if tier_val == "tier_1" and trig_low not in _TIER1_PROMOTION_TRIGGERS and not operator_ok:
        logger.debug("suppressed silent Tier-1 promotion (%s, trigger=%s)", scope_id, trigger)
        return None
    steps = _steps_in_scope(conn, scope_id)
    notes_path = _promotion_notes(
        conn,
        scope,
        scope_id,
        steps,
        trigger=trigger,
        reason=reason,
        blocker_text=blocker_text,
        step_id=step_id,
    )
    coord_step_id = _create_step(
        conn,
        scope_id,
        name="coordinator",
        role_profile="coordinator",
        objective=(
            "Take over coordination after a structural blocker in the Primary direct graph. "
            f"Trigger: {trigger}. Read NOTES.md at {notes_path or '.swarm/brain/NOTES.md'}, "
            f"resolve the blocker ({_clip(reason, 600)}), re-plan remaining steps, and preserve verified work."
        ),
        lane_key="coordinator",
        extra_packet={
            "promotion": True,
            "promotion_trigger": trigger,
            "promotion_reason": _clip(reason, 1000),
            "notes_path": notes_path,
            "blocker_state": _clip(blocker_text or reason, 4000),
            "from_step_id": int(step_id or 0),
        },
    )
    promo_meta = {
        "trigger": trigger,
        "reason": _clip(reason, 1000),
        "from_step_id": int(step_id or 0),
        "coordinator_step_id": int(coord_step_id or 0),
        "notes_path": notes_path,
        "ts": time.time(),
    }
    promo_patch = {
        "needs_coordinator": True,
        "launch_mode": "promoted",
        "promotion": promo_meta,
    }
    patch_fn = getattr(_bus, "scope_patch_loop_spec", None)
    try:
        if callable(patch_fn):
            lp = patch_fn(conn, scope_id, promo_patch) or dict(promo_patch)
        else:
            lp = _scope_loop_spec(scope)
            lp.update(promo_patch)
            _db_write(
                conn,
                lambda: conn.execute(
                    "UPDATE scopes SET loop_spec_json=? WHERE scope_id=?",
                    (json.dumps(lp, ensure_ascii=False), scope_id),
                ),
            )
    except Exception as exc:
        logger.warning("promote_primary_led_scope loop_spec patch failed for scope=%s: %s", scope_id, exc)
        lp = dict(promo_patch)
    setter = getattr(_bus, "runtime_kv_set", None)
    if callable(setter):
        with contextlib.suppress(Exception):
            setter(conn, scope_id, "promotion_to_coordinator", dict(lp["promotion"]))
    spawn_res: Any = None
    try:
        spawn_res = spawn_step(ctx, conn, scope_id, int(coord_step_id or 0))
    except Exception as exc:
        spawn_res = {"ok": False, "error": str(exc)}
    spawned_ok = isinstance(spawn_res, dict) and spawn_res.get("ok") is not False
    if not spawned_ok:
        owner_sid = str(scope.get("owner_session") or "")
        if owner_sid:
            with contextlib.suppress(Exception):
                notify_owner_or_wake(
                    conn,
                    str(scope.get("root_swarm_id") or scope_id),
                    scope_id,
                    owner_sid,
                    f"[System note: swarm scope={scope_id} kind=replan]\n"
                    f"Primary-direct graph hit a structural blocker ({trigger}): {_clip(reason, 800)}. "
                    f"Promotion attempted; notes: {notes_path or '.swarm/brain/NOTES.md'}. "
                    "Re-plan the DAG with hive_scope(action='launch', steps=[...]) or spawn @coordinator.",
                    ctx=ctx,
                    audience="primary",
                    by_session="promotion",
                    bypass_dedup=True,
                )
    signal_board_event()
    return {
        "ok": True,
        "action": "promoted_to_coordinator" if spawned_ok else "promotion_replan_wake",
        "scope_id": scope_id,
        "trigger": trigger,
        "reason": _clip(reason, 600),
        "coordinator_step_id": int(coord_step_id or 0),
        "notes_path": notes_path,
        "spawn": spawn_res,
        "promoted_from": "primary_direct",
        "baton_engine": True,
    }


def _latest_blocker_text(conn: Any, scope_id: str) -> str:
    try:
        rows = conn.execute(
            "SELECT body FROM messages WHERE scope_id=? AND kind='blocker' ORDER BY id DESC LIMIT 5",
            (scope_id,),
        ).fetchall()
    except Exception:
        return ""
    texts = [str(r["body"] or "") for r in rows if (r["body"] or "").strip()]
    return "\n".join(texts[:3])


def _verifier_fail_count(conn: Any, scope_id: str, target_step_id: int) -> int:
    try:
        rows = conn.execute(
            "SELECT meta_json, body FROM artifacts WHERE scope_id=? AND step_id=? AND type='verdict' ORDER BY id ASC",
            (scope_id, int(target_step_id)),
        ).fetchall()
    except Exception:
        return 0
    count = 0
    for r in rows:
        meta = _json_loads(r["meta_json"], {})
        verdict = str((meta or {}).get("verdict") or "").strip().upper()
        # SB-01: exact canonical verdict enum (never substring match "FAIL" in "NOT_FAIL" / prose).
        if verdict == "FAIL":
            count += 1
    return count


def _maybe_promote_on_step_friction(
    ctx: Any,
    conn: Any,
    scope: dict,
    step: dict,
    *,
    status: str,
    packet: dict,
) -> dict[str, Any] | None:
    """Promote a Primary-direct scope when a structural blocker lands mid-flight."""
    if not _scope_is_primary_direct(scope):
        return None
    # LOOP-01: never trigger coordinator promotion because a verifier/judge reported blocked —
    # only builder blockers indicate under-planned implementation.
    try:
        if resolve_role_profile(str(step.get("role_profile") or "")).can_judge:
            return None
    except Exception:
        if str(step.get("role_profile") or "").strip().lower() in ("verifier", "judge", "critic", "auditor"):
            return None
    scope_id = str(scope.get("scope_id") or scope.get("root_swarm_id") or "")
    step_id = int(step.get("step_id") or 0)
    blocker_txt = _latest_blocker_text(conn, scope_id)
    if blocker_txt and _BLOCKER_DECOMPOSITION_RE.search(blocker_txt):
        return promote_primary_led_scope(
            ctx,
            conn,
            scope,
            trigger="blocker_message",
            reason=blocker_txt,
            blocker_text=blocker_txt,
            step_id=step_id,
        )
    if str(status or "").lower() == "blocked":
        reason = str(
            packet.get("blocker")
            or packet.get("blocked_reason")
            or packet.get("summary")
            or blocker_txt
            or "builder submitted outcome='blocked'"
        ).strip()
        return promote_primary_led_scope(
            ctx,
            conn,
            scope,
            trigger="blocked_step",
            reason=reason,
            blocker_text=blocker_txt or reason,
            step_id=step_id,
        )
    return None


def wake_fact_subscribers(
    ctx: Any,
    conn: Any,
    scope_id: str,
    fact_key: str,
    fact_value: Any = None,
) -> list[int]:
    """Auto-wake dormant/waiting steps subscribed to `fact_key` via bus.matching_fact_subscribers."""
    sub_fn = getattr(_bus, "matching_fact_subscribers", None)
    if not callable(sub_fn) or conn is None or not scope_id or not fact_key:
        return []
    try:
        matches = sub_fn(conn, scope_id, fact_key) or []
    except Exception as exc:
        logger.debug("matching_fact_subscribers failed (%s / %s): %s", scope_id, fact_key, exc)
        return []
    if not matches:
        return []
    sc = _bus.scope_get(conn, scope_id) or {}
    root_id = str(sc.get("root_swarm_id") or scope_id)
    woken_ids: list[int] = []
    val_preview = _clip(
        fact_value if isinstance(fact_value, str) else json.dumps(fact_value, ensure_ascii=False),
        240,
    )
    for st in matches:
        st_id = int(st.get("step_id") or 0)
        if st_id <= 0:
            continue
        cs = str(st.get("child_session") or "").strip()
        if cs:
            wres = wake_teammate(
                root_id,
                scope_id,
                cs,
                f"Subscribed fact updated: {fact_key} = {val_preview}",
                ctx=ctx,
                conn=conn,
                by_session="fact_trigger",
                reason="fact_triggered",
                step_id=st_id,
                bypass_breaker=True,
            )
            if isinstance(wres, dict) and wres.get("ok"):
                woken_ids.append(st_id)
        else:
            sp_res = spawn_step(ctx, conn, scope_id, st_id)
            if isinstance(sp_res, dict) and sp_res.get("ok"):
                woken_ids.append(st_id)
    return woken_ids


def _is_scope_user_stopped_ram(scope_id: str) -> bool:
    """Check the in-RAM user-STOP fence in ``_hooks.lifecycle`` (fail-safe)."""
    sid = str(scope_id or "").strip()
    if not sid:
        return False
    mod = None
    root = (__package__ or "").rpartition(".")[0]
    for dotted in ([f"{root}._hooks.lifecycle"] if root else []) + ["_hooks.lifecycle"]:
        mod = sys.modules.get(dotted)
        if mod is not None:
            break
    if mod is None:
        for name, loaded in list(sys.modules.items()):
            if name.endswith("._hooks.lifecycle") and loaded is not None:
                mod = loaded
                break
    if mod is None:
        for dotted in ([f"{root}._hooks.lifecycle"] if root else []) + ["_hooks.lifecycle"]:
            try:
                mod = importlib.import_module(dotted)
                break
            except Exception:
                mod = None
    fn = getattr(mod, "is_scope_user_stopped", None) if mod is not None else None
    if callable(fn):
        with contextlib.suppress(Exception):
            return bool(fn(sid))
    return False


def _scope_user_stopped(conn: Any, scope: dict | None, scope_id: str = "") -> bool:
    """True when *scope_id* (or its root) is fenced by an explicit user STOP."""
    row = scope or {}
    sid = str(scope_id or row.get("scope_id") or "").strip()
    root_id = str(row.get("root_swarm_id") or "").strip()
    if (sid and _is_scope_user_stopped_ram(sid)) or (root_id and root_id != sid and _is_scope_user_stopped_ram(root_id)):
        return True
    spec = _json_loads(row.get("loop_spec_json"), {})
    if isinstance(spec, dict) and bool(spec.get("user_stopped")):
        return True
    if conn is not None and sid:
        with contextlib.suppress(Exception):
            fresh = _bus.scope_get(conn, sid)
            if isinstance(fresh, dict):
                f_spec = _json_loads(fresh.get("loop_spec_json"), {})
                if isinstance(f_spec, dict) and bool(f_spec.get("user_stopped")):
                    return True
    return False


def _scope_suspended(conn: Any, scope: dict | None, scope_id: str = "") -> bool:
    """True when *scope* is suspended at the scope level (TOPO-07).

    Read from the row the caller already has (``state`` or ``loop_spec_json["suspended"]``) and
    then, as a belt-and-braces re-read, from ``_bus.scope_is_paused``. Row-first ordering matters:
    the scope flag is the *precedence* signal for the runner and the close gate, so it must not
    depend on a facade lookup that a differently-built bus could omit.
    """
    row = scope or {}
    if str(row.get("state") or "").strip().lower() == "suspended":
        return True
    spec = _json_loads(row.get("loop_spec_json"), {})
    if isinstance(spec, dict) and bool(spec.get("suspended")):
        return True
    fn = getattr(_bus, "scope_is_paused", None)
    if callable(fn) and scope_id:
        try:
            return bool(fn(conn, scope_id))
        except Exception:
            return False
    return False


def _is_p3_pocket(scope: dict) -> bool:
    """True for the flat pocket preset (TOPO-08 / FRIC-10).

    A ``P3`` scope (or a ``C`` tier that never recorded a profile) has one builder and one
    verifier and no coordinator seat, so the builder's submit can chain straight into the
    verifier and the verifier's PASS can close the scope — three turns, no orchestration turn.
    """
    spec = _json_loads(scope.get("loop_spec_json"), {})
    profile = str((spec or {}).get("profile") or "").strip().upper() if isinstance(spec, dict) else ""
    if profile:
        return profile == "P3"
    return str(scope.get("tier") or "").strip().upper() == "C"


def _step_worktree(conn: Any, scope_id: str, step: dict, packet: dict) -> tuple[str, str]:
    """``(worktree_path, branch_name)`` the step actually wrote in (packet first, roster second)."""
    wt_path = str(packet.get("worktree_path") or "").strip()
    branch = str(packet.get("branch_name") or "").strip()
    if not wt_path and step.get("child_session"):
        member = _bus.member_row(conn, scope_id, str(step["child_session"]))
        wt_path = str((member or {}).get("worktree_path") or "").strip()
    return wt_path, branch


def _p3_autochain_verifier(
    ctx: Any,
    conn: Any,
    scope: dict,
    step: dict,
    packet: dict,
    *,
    step_id: int,
    attempt: int,
) -> dict | None:
    """TOPO-08 / FRIC-10: dispatch the pocket verifier on the builder's own tree.

    Returns the completed-turn payload when a verifier was created and spawned, else ``None``
    so the caller continues with its normal flow. The verifier is bound to the builder's
    worktree and branch (``verify_of_step`` also makes the judge workspace binder point at it),
    so it tests the candidate tree rather than a stale ``project_root``.
    """
    scope_id = str(scope.get("scope_id") or "")
    coder_sid = str(step.get("child_session") or "")
    lane = str(step.get("lane_key") or step.get("name") or f"step-{step_id}")
    wt_path, branch = _step_worktree(conn, scope_id, step, packet)
    acceptance = str(step.get("evidence_cmd") or packet.get("acceptance_cmd") or "").strip()
    extra: dict[str, Any] = {
        "verify_of_step": int(step_id),
        "target_step_id": int(step_id),
        "verify_of_attempt": int(attempt),
        "coder_session": coder_sid,
        "p3_autochain": True,
        "pocket_turns": 3,
    }
    if wt_path:
        extra["verify_worktree_path"] = wt_path
        extra["worktree_path"] = wt_path
    if branch:
        extra["verify_branch"] = branch
    p3_bundle = _precompute_verifier_bundle(ctx, conn, scope, scope_id, step, [step])
    if p3_bundle and isinstance(p3_bundle.get("fields"), dict) and p3_bundle["fields"]:
        extra["precomputed_verify_bundle"] = p3_bundle["fields"]
    v_step_id = _create_step(
        conn,
        scope_id,
        name=f"verify-{lane}",
        role_profile="verifier",
        objective=(
            f"Independently verify step {step_id} ({lane}) attempt {attempt} in the builder's own "
            "worktree: run the acceptance command, read the diff, and submit PASS or FAIL."
        ),
        acceptance_cmd=acceptance,
        lane_key=f"verify-{lane}-a{attempt}",
        extra_packet=extra,
    )
    if int(v_step_id or 0) <= 0:
        return None
    spawn_res = spawn_step(ctx, conn, scope_id, int(v_step_id))
    return {
        "ok": True,
        "action": "p3_spawned_verifier",
        "scope_id": scope_id,
        "verified_step_id": int(step_id),
        "verifier_step_id": int(v_step_id),
        "verify_worktree_path": wt_path,
        "verify_branch": branch,
        "pocket_profile": "P3",
        "turns_used": 2,
        "spawn": spawn_res,
    }


def _p3_finalize_verified_close(
    ctx: Any,
    conn: Any,
    scope: dict,
    *,
    verified_step_id: int,
    verdict_text: str = "",
) -> dict | None:
    """Close a pocket scope once its verifier recorded PASS (TOPO-08)."""
    scope_id = str(scope.get("scope_id") or "")
    close_fn = getattr(_bus, "scope_close", None)
    if not callable(close_fn):
        return None
    paused_ids_fn = getattr(_bus, "paused_step_ids", None)
    if callable(paused_ids_fn):
        with contextlib.suppress(Exception):
            if paused_ids_fn(conn, scope_id):
                # TOPO-07: a parked lane still owns unfinished work; a PASS elsewhere cannot
                # close the scope past it.
                return None
    if _scope_suspended(conn, scope, scope_id):
        # TOPO-07 precedence: a suspended scope is not closed by a verdict that landed before the
        # pause was applied — the resume decides, so operator intent always outranks the loop.
        return None
    summary = f"Verified close: step #{verified_step_id} passed independent verification."
    if verdict_text:
        summary = f"{summary} {_clip(verdict_text, 200)}"
    try:
        res = close_fn(conn, scope_id, "verifier", summary=summary[:400])
    except Exception as exc:
        logger.debug("p3 verified close skipped: %s", exc)
        return None
    if not isinstance(res, dict) or not res.get("closed"):
        return None
    _finalize_verified_close_side_effects(
        conn,
        scope,
        scope_id,
        ctx=ctx,
        verified=bool(res.get("verified", True)),
    )
    return {
        "ok": True,
        "action": "p3_verified_close",
        "scope_id": scope_id,
        "verified_step_id": int(verified_step_id),
        "scope_ids": list(res.get("scope_ids") or []),
        "closed_by": str(res.get("closed_by") or "verifier"),
        "turns_used": 3,
        "pocket_profile": "P3",
    }


# ---------------------------------------------------------------------------
# Wave 29.1 — Deterministic Python Baton Engine
#
# Routine DAG transitions (downstream dispatch, builder->verifier, verifier
# retry/close) execute in Python without waking an LLM @coordinator. Only
# genuine structural exceptions (blocked/frozen lanes, merge conflicts, missing
# plan/ledger obligations) route to a human/coordinator/primary wake.
# ---------------------------------------------------------------------------
BATON_HANDOFF_BUDGET_MS = 100.0


def _baton_now_ms() -> float:
    return time.monotonic() * 1000.0


def _baton_ms_since(start_ms: float) -> float:
    return round(max(0.0, _baton_now_ms() - start_ms), 2)


def _baton_project_root(scope: dict, steps: list[dict] | None = None) -> str:
    """Best-effort project root for integration/chore/ledger checks."""
    spec = _json_loads((scope or {}).get("loop_spec_json"), {})
    if isinstance(spec, dict):
        root = str(spec.get("project_root") or spec.get("cwd") or "").strip()
        if root:
            return root
    for st in steps or []:
        pkt = _json_loads(st.get("work_packet_json"), {})
        if not isinstance(pkt, dict):
            continue
        root = str(pkt.get("project_root") or pkt.get("cwd") or pkt.get("workspace_root") or "").strip()
        if root:
            return root
    return ""


def _baton_bus_root(conn: Any) -> str:
    try:
        for row in conn.execute("PRAGMA database_list").fetchall():
            db_p = str(row[2] if len(row) > 2 else "").strip()
            if db_p and db_p != ":memory:":
                return os.path.dirname(os.path.abspath(db_p))
    except Exception:
        pass
    return ""


def _baton_step_is_builder(step: dict) -> bool:
    role = str(step.get("role_profile") or "coder")
    try:
        prof = resolve_role_profile(role)
        pkt = _json_loads(step.get("work_packet_json"), {})
        eff = resolve_effective_write_policy(
            prof,
            allowed_paths=(pkt.get("allowed_paths") if isinstance(pkt, dict) else None),
            read_only=(pkt.get("read_only") if isinstance(pkt, dict) else None),
        )
    except Exception:
        return False
    return bool(
        eff.can_write
        and not prof.can_judge
        and not is_coordinator_role(prof.name)
        and prof.name != "refinery"
    )


def _baton_has_live_coordinator(conn: Any, scope_id: str) -> bool:
    """True when a coordinator/lead seat is present (managed coordination mode)."""
    try:
        row = conn.execute(
            "SELECT 1 FROM roster WHERE scope_id = ? AND LOWER(role_profile) IN ('coordinator','lead') "
            "AND state != 'retired' LIMIT 1",
            (scope_id,),
        ).fetchone()
        return row is not None
    except Exception:
        return False


def _baton_builders(steps: list[dict]) -> list[dict]:
    return [s for s in steps if _baton_step_is_builder(s)]


def _baton_builders_all_done(builders: list[dict]) -> bool:
    if not builders:
        return False
    return all(str(b.get("status") or "").lower() in ("done", "skipped") for b in builders)


def _baton_builder_pairs(builders: list[dict]) -> list[list[int]]:
    return [
        [int(b.get("step_id") or 0), max(1, int(b.get("attempt") or 1))]
        for b in builders
        if int(b.get("step_id") or 0) > 0
    ]


def _baton_signature(pairs: list[list[int]]) -> str:
    return json.dumps(sorted(pairs), separators=(",", ":"))


def _baton_verifier_pairs(
    conn: Any,
    scope_id: str,
    *,
    builders: list[dict] | None = None,
) -> set[tuple[int, int]]:
    """Every (builder_step_id, attempt) already covered by a live/pending or PASSed verifier."""
    pairs: set[tuple[int, int]] = set()
    builder_attempts: dict[int, int] = {}
    for b in builders or ():
        bsid = int(b.get("step_id") or 0)
        if bsid > 0:
            builder_attempts[bsid] = max(1, int(b.get("attempt") or 1))
    try:
        rows = conn.execute(
            "SELECT step_id, role_profile, status, work_packet_json, depends_on_json FROM steps WHERE scope_id = ?",
            (scope_id,),
        ).fetchall()
    except Exception:
        return pairs
    for r in rows:
        prof = resolve_role_profile(str(r["role_profile"] or ""))
        if not prof.can_judge:
            continue
        r_status = str(r["status"] or "").lower()
        if r_status in ("skipped", "cancelled", "canceled", "failed", "blocked"):
            continue
        pkt = _json_loads(r["work_packet_json"], {})
        if not isinstance(pkt, dict):
            pkt = {}
        raw_all = pkt.get("baton_verify_pairs")
        target = int(pkt.get("verify_of_step") or pkt.get("target_step_id") or 0)
        att = max(1, int(pkt.get("verify_of_attempt") or 1))
        dep_ids: list[int] = []
        raw_deps = _json_loads(r["depends_on_json"], None)
        if isinstance(raw_deps, dict):
            raw_deps = raw_deps.get("all") or raw_deps.get("deps") or []
        if isinstance(raw_deps, (list, tuple)):
            for d in raw_deps:
                with contextlib.suppress(TypeError, ValueError):
                    di = int(d)
                    if di > 0:
                        dep_ids.append(di)
        if r_status == "done":
            # A completed verifier round only covers its builder attempts when it PASSED.
            # A FAIL verdict led to a retry round and must not suppress the next verifier.
            passed = False
            try:
                chk_target = target if target > 0 else (dep_ids[0] if dep_ids else 0)
                chk_att = att if target > 0 else builder_attempts.get(chk_target, 1)
                if chk_target > 0:
                    vrow = conn.execute(
                        "SELECT meta_json FROM artifacts WHERE scope_id = ? AND step_id = ? AND attempt = ? "
                        "AND type = 'verdict' ORDER BY id DESC LIMIT 1",
                        (scope_id, chk_target, chk_att),
                    ).fetchone()
                    if vrow is not None:
                        vmeta = _json_loads(vrow["meta_json"], {})
                        passed = str((vmeta or {}).get("verdict") or "").strip().upper() == "PASS"
            except Exception:
                passed = False
            if not passed:
                continue
        if isinstance(raw_all, list) and raw_all:
            for pair in raw_all:
                if isinstance(pair, (list, tuple)) and len(pair) == 2:
                    with contextlib.suppress(Exception):
                        pairs.add((int(pair[0]), int(pair[1])))
        if target > 0:
            pairs.add((target, att))
        # Recognize explicit verifier steps wired only via depends_on_json.
        for dep_id in dep_ids:
            if not builder_attempts or dep_id in builder_attempts:
                pairs.add((dep_id, builder_attempts.get(dep_id, 1)))
    return pairs


def _baton_run_chore(
    ctx: Any,
    conn: Any,
    scope: dict,
    scope_id: str,
    steps: list[dict],
) -> dict[str, Any] | None:
    """Run the @chore auto-format sweep once before verifier dispatch (when enabled)."""
    spec = _json_loads(scope.get("loop_spec_json"), {})
    if isinstance(spec, dict) and (spec.get("chore_sweep") is False or spec.get("auto_format") is False):
        return None
    if not _runtime_cfg_flag(ctx, "chore_sweep", True):
        return None
    if not _runtime_cfg_flag(ctx, "auto_format", True):
        return None
    proj = _baton_project_root(scope, steps)
    if not proj or not os.path.isdir(proj):
        return None
    # Idempotent: one sweep artifact per scope is enough for the verifier round.
    with contextlib.suppress(Exception):
        if conn.execute(
            "SELECT 1 FROM artifacts WHERE scope_id = ? AND name = ? LIMIT 1",
            (scope_id, f"chore_sweep:{scope_id}"),
        ).fetchone() is not None:
            return None
    chore_mod = None
    try:
        from . import chore_crew as chore_mod  # type: ignore[import-not-found]
    except Exception:
        try:
            from _runner import chore_crew as chore_mod  # type: ignore[no-redef]
        except Exception:
            chore_mod = None
    if chore_mod is None:
        return None
    try:
        sweep = chore_mod.run_chore_sweep(proj)
    except Exception:
        return None
    summary = {
        "ok": bool(sweep.get("ok")),
        "summary": str(sweep.get("summary") or ""),
        "ran": [r.get("tool") for r in (sweep.get("ran") or [])],
        "debug_prints_removed": int((sweep.get("debug_cleanup") or {}).get("removed_count") or 0),
        "parity_ok": bool((sweep.get("parity") or {}).get("ok")),
    }
    # CHORE-IDEM: record the sweep artifact even on clean repos so @chore does not re-run every round.
    with contextlib.suppress(Exception):
        art_ch = getattr(_bus, "artifact_add", None)
        if callable(art_ch):
            art_ch(
                conn,
                scope_id,
                "baton",
                f"chore_sweep:{scope_id}",
                "report",
                json.dumps({"summary": summary, "sweep": sweep}, ensure_ascii=False)[:20000],
                meta={"kind": "chore_sweep", **summary},
            )
    return summary


def _next_round_verifier_lane(steps: list[dict]) -> str:
    """Return a clean multi-builder round verifier name (``verify-round`` or ``verify-round-N``)."""
    existing_names = {
        str(s.get("lane_key") or s.get("name") or "").strip().lower()
        for s in (steps or ())
    }
    if "verify-round" not in existing_names:
        return "verify-round"
    idx = 2
    while f"verify-round-{idx}" in existing_names:
        idx += 1
    return f"verify-round-{idx}"


def _baton_dispatch_verifier(
    ctx: Any,
    conn: Any,
    scope: dict,
    scope_id: str,
    steps: list[dict],
    builders: list[dict],
) -> dict[str, Any] | None:
    """Create + spawn the independent verifier for the current builder round."""
    pairs = _baton_builder_pairs(builders)
    existing_pairs = _baton_verifier_pairs(conn, scope_id, builders=builders)
    need = sorted(
        ((int(sid), int(att)) for sid, att in pairs if (int(sid), int(att)) not in existing_pairs),
        key=lambda p: (p[0], p[1]),
    )
    if not need:
        return None
    is_round_verifier = len(builders) > 1
    builder_dep_ids = sorted(
        {int(b.get("step_id") or 0) for b in builders if int(b.get("step_id") or 0) > 0}
    )
    # Target the owning builder deterministically by lowest uncovered step_id so FAIL retry_brief
    # routes home cleanly; multi-builder rounds carry round_verifier=True and all depends_on IDs.
    target_sid, target_att = need[0]
    target = next((b for b in builders if int(b.get("step_id") or 0) == target_sid), builders[0])
    lane = str(target.get("lane_key") or target.get("name") or f"step-{target_sid}")
    coder_sid = str(target.get("child_session") or "")
    acceptance_cmds = []
    for b in builders:
        bpkt = _json_loads(b.get("work_packet_json"), {})
        b_acc = bpkt.get("acceptance_cmd") if isinstance(bpkt, dict) else ""
        acceptance_cmds.append(str(b.get("evidence_cmd") or b_acc or "").strip())
    _acc_sep = "; " if os.name == "nt" else " && "
    acceptance = _acc_sep.join(dict.fromkeys(c for c in acceptance_cmds if c))
    # Reuse any non-retired judge seat (not just role='verifier') so its warm
    # context/route is resumed instead of spawning a duplicate judge.
    existing_v = _find_reusable_judge_member(conn, scope_id, exclude_sessions=(str(scope.get("owner_session") or ""),))
    if existing_v is not None and existing_v.get("role_name"):
        v_lane = str(existing_v["role_name"])
    elif is_round_verifier:
        v_lane = _next_round_verifier_lane(steps)
    else:
        v_lane = f"verify-{lane}"
    sig = _baton_signature(pairs)
    first_chore = _baton_run_chore(ctx, conn, scope, scope_id, steps)
    # Wave 29.4: hand the verifier the obligation-falsification matrix, the
    # multi-builder cohesion checklist and (when seams exist) the fast 1-turn
    # Cohesion Finisher directive.  Fail-safe: missing helper => empty dict.
    verifier_meta: dict[str, Any] = {}
    with contextlib.suppress(Exception):
        _meta_fn = getattr(_bus, "verifier_obligation_packet", None)
        if callable(_meta_fn):
            _builder_pkts = [_json_loads(b.get("work_packet_json"), {}) for b in builders]
            _target_pkt = _json_loads(target.get("work_packet_json"), {})
            _cand_dir, _ = _step_worktree(conn, scope_id, target, _target_pkt)
            verifier_meta = _meta_fn(
                conn,
                scope_id,
                _builder_pkts,
                project_root=_baton_project_root(scope, steps),
                candidate_dir=_cand_dir,
                builders_in_round=len(builders),
            ) or {}
    # Wave 30.1A / Pod B seam: deterministically precompute the verification bundle
    # (builder tests + obligation probe + diff) in Python BEFORE waking the verifier.
    # Fail-safe when _runner/parallel_verify.py is absent. A deterministic failure of
    # the builder's own declared tests routes straight back to @coder instead of
    # spending a judge turn.
    bundle_info = _precompute_verifier_bundle(ctx, conn, scope, scope_id, target, builders)
    bundle_fields: dict[str, Any] = (
        dict(bundle_info.get("fields") or {}) if isinstance(bundle_info, dict) else {}
    )
    bundle_obj = bundle_info.get("bundle") if isinstance(bundle_info, dict) else None
    if bundle_obj is not None:
        decision: dict[str, Any] = {}
        pv_mod = _parallel_verify_module()
        sc_fn = getattr(pv_mod, "short_circuit_retry_decision", None) if pv_mod is not None else None
        if not callable(sc_fn):
            sc_fn = _default_short_circuit_retry_decision
        if callable(sc_fn):
            try:
                raw_dec = sc_fn(bundle_obj)
                if isinstance(raw_dec, dict):
                    decision = raw_dec
            except Exception as exc:
                logger.warning("short_circuit_retry_decision failed for scope=%s: %s", scope_id, exc)
        if decision.get("short_circuit") and decision.get("retry"):
            fail_txt = str(decision.get("failure_text") or "").strip()
            if not fail_txt:
                fail_txt = "; ".join(str(r) for r in (decision.get("reasons") or []) if r) or "precomputed verification failed"
            src_tag = str(decision.get("source") or "builder_test").strip()
            reason_code = "obligation_probe_failed" if src_tag == "obligation_probe" else "builder_tests_failed"
            try:
                retry_res = _retry_or_freeze_coder(
                    ctx,
                    conn,
                    scope,
                    int(target_sid),
                    reason_code,
                    failure_delta=fail_txt[:2400],
                    attempt_hint=int(target_att),
                    allow_reshape=False,
                )
                if isinstance(retry_res, dict):
                    retry_res.setdefault("baton_engine", True)
                    retry_res.setdefault("owned_by_step_id", int(target_sid))
                    retry_res["precomputed_verify"] = {
                        "builder_test_rc": getattr(bundle_obj, "builder_test_rc", -1),
                        "obligation_rc": getattr(bundle_obj, "obligation_rc", None),
                        "short_circuit_source": src_tag,
                        "short_circuit_sources": list(decision.get("sources") or []),
                    }
                    return retry_res
            except Exception as exc:
                logger.warning(
                    "short-circuit _retry_or_freeze_coder failed for scope=%s step=%s (%s): %s",
                    scope_id,
                    target_sid,
                    reason_code,
                    exc,
                )
    _covered_labels = ", ".join(
        f"#{int(b.get('step_id') or 0)} ({b.get('lane_key') or b.get('name') or b.get('step_id')})"
        for b in builders
    )
    v_step_id = _create_step(
        conn,
        scope_id,
        name=v_lane,
        role_profile="verifier",
        objective=(
            f"Independently verify the completed work round ({_covered_labels}) for this scope. "
            "Check every acceptance criterion and source requirement directly against the delivered artifacts, "
            "identify any gaps or unsupported claims, and submit PASS or FAIL with structured verdict_data."
        ),
        acceptance_cmd=acceptance,
        depends_on=builder_dep_ids if is_round_verifier else (),
        lane_key=v_lane,
        extra_packet={
            "verify_of_step": int(target_sid),
            "target_step_id": int(target_sid),
            "verify_of_attempt": int(target_att),
            "coder_session": coder_sid,
            "baton_engine": True,
            "round_verifier": is_round_verifier,
            "baton_signature": sig,
            "baton_verify_pairs": pairs,
            "verify_all_builders": [int(b.get("step_id") or 0) for b in builders],
            "verify_all_attempts": {str(b.get("step_id") or 0): max(1, int(b.get("attempt") or 1)) for b in builders},
            **({"precomputed_verify_bundle": bundle_fields} if bundle_info else {}),
            **verifier_meta,
        },
    )
    if int(v_step_id or 0) <= 0:
        return None
    spawn_res = spawn_step(ctx, conn, scope_id, int(v_step_id))
    out: dict[str, Any] = {
        "ok": True,
        "action": "baton_spawned_verifier",
        "scope_id": scope_id,
        "verified_step_id": int(target_sid),
        "verifier_step_id": int(v_step_id),
        "verifier_pairs": pairs,
        "baton_engine": True,
        "turns_used": 2,
        "spawn": spawn_res,
    }
    if first_chore:
        out["chore"] = first_chore
    return out


def _verdict_retry_payload(verdict_art: dict | None, reason_text: str) -> dict[str, Any]:
    """Structured retry_brief (failed_checks + falsifier) from a FAIL verdict artifact."""
    meta = _json_loads((verdict_art or {}).get("meta_json"), {})
    if not isinstance(meta, dict):
        meta = {}
    vd = meta.get("verdict_data") if isinstance(meta.get("verdict_data"), dict) else {}
    failed_checks = vd.get("failed_checks") or meta.get("failed_checks") or []
    falsifier = str(vd.get("falsifier") or meta.get("falsifier") or "").strip()
    brief = ""
    fmt = getattr(_bus, "format_retry_directives", None)
    if callable(fmt):
        with contextlib.suppress(Exception):
            brief = str(
                fmt(
                    failed_checks=failed_checks,
                    falsifier=falsifier,
                    summary=str(reason_text or ""),
                    feedback=str(reason_text or ""),
                )
                or ""
            )
    if not brief:
        brief = str(reason_text or "").strip()
    return {
        "retry_brief": brief[:2400],
        "failed_checks": list(failed_checks) if isinstance(failed_checks, list) else failed_checks,
        "falsifier": falsifier[:800],
        "verdict_source": str((verdict_art or {}).get("name") or "verdict"),
    }


def _baton_required_items_status(scope: dict, scope_id: str, steps: list[dict]) -> dict[str, Any]:
    """Check required PLAN.json / ledger.json items for the scope (pass by default when absent)."""
    pending: list[str] = []
    checked: list[str] = []
    proj = _baton_project_root(scope, steps)
    if not proj or not os.path.isdir(proj):
        return {"ok": True, "pending": pending, "checked": checked, "project_root": proj}
    # Ledger: every declared item must have passes=true.
    bdir = _scope_brain_dir(proj, scope_id)
    ledger_path = os.path.join(bdir, "ledger.json")
    if os.path.isfile(ledger_path):
        with contextlib.suppress(Exception):
            with open(ledger_path, encoding="utf-8", errors="replace") as _lf:
                data = json.loads(_lf.read())
            items = data.get("items") if isinstance(data, dict) else data
            if isinstance(items, list):
                for raw in items:
                    if not isinstance(raw, dict):
                        continue
                    lid = str(raw.get("id") or "").strip()
                    if not lid:
                        continue
                    checked.append(f"ledger:{lid}")
                    if not bool(raw.get("passes")):
                        pending.append(f"ledger:{lid}")
    # PLAN.json: required workstreams / items must be done/passed.
    coord_dir = _scope_coordinator_dir(scope_id, bdir)
    plan_candidates = (
        os.path.join(coord_dir, "PLAN.json") if coord_dir else "",
        os.path.join(bdir, "coordinator", "PLAN.json"),
        os.path.join(bdir, "PLAN.json"),
    )
    done_words = {"done", "passed", "pass", "verified", "complete", "completed"}

    def _item_done(entry: Any) -> bool:
        if isinstance(entry, dict):
            if "passes" in entry:
                return bool(entry.get("passes"))
            if "done" in entry:
                return bool(entry.get("done"))
            return str(entry.get("status") or "").lower() in done_words
        return str(entry or "").lower() in done_words

    for ppath in plan_candidates:
        if not os.path.isfile(ppath):
            continue
        with contextlib.suppress(Exception):
            with open(ppath, encoding="utf-8", errors="replace") as _pf:
                plan = json.loads(_pf.read())
            if isinstance(plan, dict):
                req = plan.get("required_items")
                if isinstance(req, list):
                    for idx, entry in enumerate(req):
                        label = str((entry.get("id") or entry.get("name") if isinstance(entry, dict) else entry) or f"item-{idx}")
                        checked.append(f"plan:{label}")
                        if isinstance(entry, dict) and entry.get("required") is False:
                            continue
                        if not _item_done(entry):
                            pending.append(f"plan:{label}")
                items = plan.get("items")
                if isinstance(items, list):
                    for idx, entry in enumerate(items):
                        if isinstance(entry, dict) and bool(entry.get("required")):
                            label = str(entry.get("id") or entry.get("name") or f"item-{idx}")
                            checked.append(f"plan:{label}")
                            if not _item_done(entry):
                                pending.append(f"plan:{label}")
                wss = plan.get("workstreams")
                if isinstance(wss, list):
                    for idx, ws in enumerate(wss):
                        if isinstance(ws, dict) and bool(ws.get("required")):
                            label = str(ws.get("id") or ws.get("name") or f"ws-{idx}")
                            checked.append(f"plan:{label}")
                            if not _item_done(ws):
                                pending.append(f"plan:{label}")
        break
    return {
        "ok": not pending,
        "pending": pending,
        "checked": checked,
        "project_root": proj,
    }


def _baton_integrate_scope_worktrees(
    conn: Any,
    scope_id: str,
    *,
    project_root: str,
    bus_root: str,
) -> dict[str, Any]:
    """Call integrate_scope_worktrees (includes VER-02 combined-tree verification)."""
    fn = None
    try:
        from . import worktrees_handback as _wh  # type: ignore[import-not-found]
        fn = getattr(_wh, "integrate_scope_worktrees", None)
    except Exception:
        try:
            from _runner import worktrees_handback as _wh  # type: ignore[no-redef]
            fn = getattr(_wh, "integrate_scope_worktrees", None)
        except Exception:
            fn = None
    if not callable(fn):
        return {"ok": True, "skipped": "integrate_unavailable"}
    try:
        res = fn(conn, scope_id, bus_root=bus_root, project_root=project_root)
        return res if isinstance(res, dict) else {"ok": True, "result": res}
    except Exception as exc:
        return {"ok": False, "error": f"integration failed: {exc}", "error_code": "integration_error"}


def _is_internal_or_scratch_deliverable(raw: Any, meta: Any = None) -> bool:
    """True when an artifact/path entry is internal bookkeeping or scratch debris (EL-24)."""
    s = str(raw or "").strip()
    if not s:
        return True
    low = s.lower()
    if low == "completion-receipt.json" or low.startswith(("scope_digest:", "structured-output-")):
        return True
    if isinstance(meta, dict):
        kind = str(meta.get("kind") or "").strip().lower()
        if kind in ("structured_output", "completion_receipt", "scope_digest"):
            return True
    norm = s.replace("\\", "/").lower()
    if "/scratch/" in norm or norm.startswith("scratch/") or norm.endswith("/scratch"):
        return True
    return False


def _anchor_deliverable_path(raw: str, anchor_root: str) -> str:
    """Anchor a relative deliverable path to ``anchor_root`` so Primary never searches $HOME."""
    s = str(raw or "").strip()
    root = str(anchor_root or "").strip()
    if not s or not root:
        return s
    if "://" in s or os.path.isabs(s) or (len(s) >= 2 and s[1] == ":" and s[0].isalpha()):
        return s
    base = root.replace("\\", "/").rstrip("/")
    rel = s.replace("\\", "/")
    while rel.startswith("./"):
        rel = rel[2:]
    return f"{base}/{rel}" if rel else base


def _collect_close_deliverables(
    conn: Any,
    scope_id: str,
    steps: list[dict[str, Any]],
    integration: dict[str, Any] | None = None,
) -> list[str]:
    """Collect deduplicated real deliverable paths (excluding raw allowed_paths, scratch, and internal blobs)."""
    seen: list[str] = []

    def _add(val: Any, meta: Any = None) -> None:
        s = str(val or "").strip()
        if _is_internal_or_scratch_deliverable(s, meta):
            return
        if s not in seen:
            seen.append(s)

    integ = integration if isinstance(integration, dict) else {}
    for k in ("changed_files", "files", "landed_files", "deliverables"):
        vals = integ.get(k)
        if isinstance(vals, (list, tuple)):
            for item in vals:
                _add(item)
    for st in steps:
        pkt = _json_loads(st.get("work_packet_json"), {})
        if not isinstance(pkt, dict):
            continue
        for k in ("deliverables", "files_changed"):
            vals = pkt.get(k)
            if isinstance(vals, (list, tuple)):
                for item in vals:
                    _add(item)
    if conn is not None and scope_id:
        with contextlib.suppress(Exception):
            for ar in conn.execute(
                "SELECT name, meta_json FROM artifacts WHERE scope_id = ? "
                "AND type IN ('file', 'deliverable', 'output', 'report') ORDER BY id ASC LIMIT 50",
                (scope_id,),
            ).fetchall():
                _add(ar["name"], _json_loads(ar["meta_json"], {}))
    return seen


def _unpack_msg_ref_local(ref: Any) -> tuple[int, int]:
    if isinstance(ref, (tuple, list)):
        mid = int(ref[0] or 0) if len(ref) > 0 else 0
        bseq = int(ref[1] or 0) if len(ref) > 1 else mid
        return mid, bseq
    if isinstance(ref, dict):
        mid = int(ref.get("id") or ref.get("msg_id") or 0)
        bseq = int(ref.get("board_seq") or ref.get("seq") or mid)
        return mid, bseq
    try:
        mid = int(ref or 0)
        return mid, mid
    except (TypeError, ValueError):
        return 0, 0


def _baton_record_completion_receipt(
    conn: Any,
    scope: dict,
    scope_id: str,
    *,
    project_root: str,
    space_path: str = "",
    deliverables: list[str] | None = None,
    integration: dict[str, Any],
    verdict_text: str = "",
    closed_by: str = "verifier",
    verified: bool = True,
) -> dict[str, Any]:
    steps = _steps_in_scope(conn, scope_id)
    deliv_list = list(deliverables) if deliverables is not None else _collect_close_deliverables(conn, scope_id, steps, integration)
    receipt: dict[str, Any] = {
        "v": 1,
        "scope_id": scope_id,
        "root_swarm_id": str(scope.get("root_swarm_id") or scope_id),
        "goal": _clip(_scope_goal_text(scope), 400),
        "state": "closed",
        "closed_by": closed_by,
        "verified": bool(verified),
        "summary": _clip(verdict_text or str(scope.get("summary") or ""), 1200),
        "project_root": project_root,
        "space_path": space_path,
        "deliverables": deliv_list,
        "steps": [
            {
                "step_id": int(s.get("step_id") or 0),
                "name": str(s.get("lane_key") or s.get("name") or ""),
                "role": str(s.get("role_profile") or ""),
                "status": str(s.get("status") or ""),
                "attempt": int(s.get("attempt") or 1),
            }
            for s in steps
        ],
        "integration": integration,
        "created_ts": time.time(),
        "baton_engine": True,
    }
    art_id = 0
    with contextlib.suppress(Exception):
        art_fn = getattr(_bus, "artifact_add", None)
        if callable(art_fn):
            body = json.dumps(receipt, ensure_ascii=False)[:20000]
            art = art_fn(
                conn,
                scope_id,
                closed_by,
                "completion-receipt.json",
                "report",
                body,
                meta={"kind": "completion_receipt", "verified": bool(verified)},
            )
            if isinstance(art, dict):
                art_id = int(art.get("id") or 0)
            elif isinstance(art, (list, tuple)) and art:
                art_id = int(art[0] or 0)
    receipt["receipt_artifact_id"] = art_id
    return receipt


def _load_record_scope_git_landing() -> Any:
    """Resolve ``_tools.scope_lifecycle.record_scope_git_landing`` without circular imports."""
    try:
        from .._tools import scope_lifecycle as _sl  # type: ignore[import-not-found]
        fn = getattr(_sl, "record_scope_git_landing", None)
        if callable(fn):
            return fn
    except Exception:
        pass
    try:
        import importlib

        _sl = importlib.import_module("_tools.scope_lifecycle")
        fn = getattr(_sl, "record_scope_git_landing", None)
        if callable(fn):
            return fn
    except Exception:
        pass
    return None


def _finalize_verified_close_side_effects(
    conn: Any,
    scope: dict[str, Any],
    scope_id: str,
    *,
    ctx: Any = None,
    project_root: str = "",
    integration: dict[str, Any] | None = None,
    verified: bool = True,
    primary_message: str = "",
    primary_by_session: str = "baton",
    primary_ticket: int = 0,
    primary_board_seq: int = 0,
) -> dict[str, Any]:
    """Unified post-close side effects shared across all verified close paths.

    Invoked by ``_baton_verified_close``, ``_p3_finalize_verified_close``, and
    ``sync_baton`` fallback close so every verified close consistently:
      1. Cancels queued resumption retries for the scope/root.
      2. Calls ``record_scope_git_landing`` when a landing SHA exists.
      3. Notifies sync waiters (``notify_scope_state_changed``) and board subscribers.
      4. Gates Primary resume strictly on ``not sync_wait_active(scope_id)``.
    """
    sid = str(scope_id or "").strip()
    sc = (_bus.scope_get(conn, sid) if sid else None) or dict(scope or {})
    root_id = str(sc.get("root_swarm_id") or sid)

    try:
        cancel_resumption_retries(scope_id=sid, root_swarm_id=root_id)
    except Exception as exc:
        logger.warning("cancel_resumption_retries failed after close for scope=%s: %s", sid, exc)

    landing_info: dict[str, Any] = {}
    integ = integration if isinstance(integration, dict) else {}
    landed_sha = str(
        integ.get("landed_sha")
        or integ.get("head_sha")
        or integ.get("commit_sha")
        or integ.get("merge_sha")
        or ""
    ).strip()
    base_sha = str(integ.get("base_sha") or integ.get("pre_land_head") or "").strip()
    if not landed_sha:
        kv_get = getattr(_bus, "runtime_kv_get", None)
        if callable(kv_get):
            with contextlib.suppress(Exception):
                kv_landed = kv_get(conn, root_id, "landed_sha", default="")
                if isinstance(kv_landed, str) and kv_landed.strip():
                    landed_sha = kv_landed.strip()
                if not base_sha:
                    kv_base = kv_get(conn, root_id, "base_sha", default="")
                    if isinstance(kv_base, str) and kv_base.strip():
                        base_sha = kv_base.strip()
    if landed_sha:
        rec_fn = _load_record_scope_git_landing()
        if callable(rec_fn):
            try:
                promote_pb = bool(_runtime_cfg_flag(ctx, "playbooks_opt_in", False))
                landing_info = rec_fn(
                    conn,
                    sid,
                    project_root=str(project_root or _baton_project_root(sc) or ""),
                    base_sha=base_sha,
                    landed_sha=landed_sha,
                    verified=bool(verified),
                    promote_toolchain=promote_pb,
                ) or {}
            except Exception as exc:
                logger.warning("record_scope_git_landing failed for scope=%s: %s", sid, exc)

    _notify_sync_wait(sid, reason="scope_closed")
    try:
        signal_board_event()
    except Exception as exc:
        logger.warning("signal_board_event failed after close for scope=%s: %s", sid, exc)

    primary_resumed = False
    owner_sid = str(sc.get("owner_session") or "")
    if primary_message and owner_sid and not _sync_wait_active(sid):
        try:
            wres = notify_owner_or_wake(
                conn,
                root_id,
                sid,
                owner_sid,
                primary_message,
                ctx=ctx,
                audience="primary",
                ticket=int(primary_ticket or 0),
                board_seq=int(primary_board_seq or 0),
                by_session=primary_by_session,
                allow_closed=True,
                bypass_dedup=True,
            )
            primary_resumed = bool(
                isinstance(wres, dict) and (wres.get("woke") or wres.get("steered") or wres.get("queued"))
            )
        except Exception as exc:
            logger.warning("primary resume after close failed for scope=%s: %s", sid, exc)

    return {
        "landing": landing_info,
        "primary_resumed": primary_resumed,
    }


def _baton_verified_close(
    ctx: Any,
    conn: Any,
    scope: dict,
    *,
    verified_step_id: int,
    verdict_text: str = "",
    verdict_art: dict | None = None,
    verifier_step_id: int = 0,
) -> dict[str, Any] | None:
    """Zero-token verifier PASS completion: integrate, receipt, close verified, resume Primary once."""
    scope_id = str(scope.get("scope_id") or "")
    if not scope_id:
        return None
    scope = _bus.scope_get(conn, scope_id) or scope
    _sc_st = str(scope.get("state") or "").strip().lower()
    if _sc_st in ("closed", "closing", "cancelled", "canceled", "retired") or scope.get("closed_ts"):
        return None
    _lp_chk = _json_loads(scope.get("loop_spec_json"), {})
    if isinstance(_lp_chk, dict) and _lp_chk.get("user_stopped"):
        return None
    if _scope_suspended(conn, scope, scope_id):
        return None
    tier = str(scope.get("tier") or "B").upper()
    if tier not in ("B", "C"):
        return None
    if _scope_needs_refinery(conn, scope_id):
        # Multi-mutator integration refinery must run first (existing path owns it).
        return None
    steps = _steps_in_scope(conn, scope_id)
    builders = _baton_builders(steps)
    if builders and not _baton_builders_all_done(builders):
        return None
    items = _baton_required_items_status(scope, scope_id, steps)
    if not items.get("ok"):
        return {
            "ok": True,
            "action": "baton_plan_items_pending",
            "scope_id": scope_id,
            "verified_step_id": int(verified_step_id),
            "pending_items": items.get("pending") or [],
            "checked_items": items.get("checked") or [],
            "baton_engine": True,
        }
    proj = str(items.get("project_root") or _baton_project_root(scope, steps) or "")
    integration = _baton_integrate_scope_worktrees(
        conn,
        scope_id,
        project_root=proj,
        bus_root=_baton_bus_root(conn),
    )
    if integration.get("ok") is False:
        # Genuine merge/integration conflict is an exception-only coordinator/primary wake.
        if _scope_is_primary_direct(scope):
            conflict_txt = str(
                integration.get("apply_error") or integration.get("error") or "cross-slice merge conflict"
            )
            promo_int = promote_primary_led_scope(
                ctx,
                conn,
                scope,
                trigger="cross_slice_merge_conflict",
                reason=conflict_txt,
                blocker_text=conflict_txt,
                step_id=int(verified_step_id),
            )
            if promo_int is not None:
                return promo_int
        target = str(scope.get("owner_session") or "")
        with contextlib.suppress(Exception):
            coord = conn.execute(
                "SELECT child_session FROM roster WHERE scope_id = ? AND LOWER(role_profile) IN ('coordinator','lead') "
                "AND state != 'retired' ORDER BY started_ts DESC LIMIT 1",
                (scope_id,),
            ).fetchone()
            if coord is not None and coord["child_session"]:
                target = str(coord["child_session"])
        if target:
            notify_owner_or_wake(
                conn,
                str(scope.get("root_swarm_id") or scope_id),
                scope_id,
                target,
                f"[Integration blocked] Scope {scope_id}: "
                f"{integration.get('apply_error') or integration.get('error') or 'merge conflict'}",
                ctx=ctx,
                audience="coordinator" if target != str(scope.get("owner_session") or "") else "primary",
                by_session=f"step:{verified_step_id}",
            )
        return {
            "ok": True,
            "action": "baton_integration_blocked",
            "scope_id": scope_id,
            "integration": integration,
            "baton_engine": True,
        }
    _covered_ids = sorted(
        {int(b.get("step_id") or 0) for b in builders if int(b.get("step_id") or 0) > 0}
        or {int(verified_step_id)}
    )
    # Never read verdict_art["step_id"] — in the DB that column holds the verified BUILDER id.
    _verifier_sid = int(verifier_step_id or 0)
    if _verifier_sid <= 0:
        for _st in steps:
            if resolve_role_profile(str(_st.get("role_profile") or "")).can_judge and str(_st.get("status") or "").lower() == "done":
                _verifier_sid = max(_verifier_sid, int(_st.get("step_id") or 0))
    _range_txt = (
        f"builder steps {', '.join(f'#{i}' for i in _covered_ids)}"
        if len(_covered_ids) > 1
        else f"step #{_covered_ids[0]}"
    )
    _ver_txt = f" (verifier step #{_verifier_sid})" if _verifier_sid > 0 else ""
    summary_txt = _clip(
        f"Verified close: {_range_txt} passed independent verification{_ver_txt}"
        + (f". {verdict_text}" if verdict_text else ""),
        400,
    ) or "Swarm verified and closed."
    # Route active multi-epoch campaigns through _campaign_round_complete BEFORE closing scope.
    campaign_res: dict[str, Any] | None = None
    with contextlib.suppress(Exception):
        campaign_res = _campaign_round_complete(
            ctx,
            conn,
            scope,
            steps,
            scope_digest=summary_txt,
            integration=integration,
        )
    if isinstance(campaign_res, dict) and campaign_res:
        camp_act = str(campaign_res.get("action") or "")
        camp_state = str(campaign_res.get("state") or "").strip().lower()
        should_close_scope = camp_act == "campaign_round_stopped" and camp_state in ("completed", "converged")
        if not should_close_scope:
            out_camp: dict[str, Any] = {
                "ok": True,
                "action": camp_act or "campaign_round_advanced",
                "scope_id": scope_id,
                "verified_step_id": int(verified_step_id),
                "verifier_step_id": _verifier_sid,
                "covered_builder_step_ids": _covered_ids,
                "closed": False,
                "verified": True,
                "integration": integration,
                "campaign": campaign_res,
                "baton_engine": True,
            }
            if camp_state == "paused":
                out_camp["paused"] = True
                out_camp["state"] = "paused"
                out_camp["pause_reason"] = str(campaign_res.get("pause_reason") or "")
                out_camp["breakers"] = list(campaign_res.get("breakers") or [])
            return out_camp
    close_fn = getattr(_bus, "scope_close", None)
    if not callable(close_fn):
        return None
    try:
        res = close_fn(conn, scope_id, "verifier", summary=summary_txt)
    except Exception as exc:
        logger.debug("baton verified close failed (%s): %s", scope_id, exc)
        return None
    if not isinstance(res, dict) or not res.get("closed"):
        return {
            "ok": True,
            "action": "baton_close_blocked",
            "scope_id": scope_id,
            "close": res if isinstance(res, dict) else {},
            "baton_engine": True,
        }
    scope_after = _bus.scope_get(conn, scope_id) or scope
    closed_by = str(res.get("closed_by") or "verifier")
    verified = bool(res.get("verified", True))
    # Persist the root scope digest (closed child scopes already write one into the parent).
    with contextlib.suppress(Exception):
        digest_txt = str(res.get("digest") or _compile_scope_digest(conn, scope_after, _steps_in_scope(conn, scope_id)))
        if digest_txt and not scope_after.get("parent_scope_id"):
            now_dig = time.time()
            dig_producer = str(scope_after.get("owner_session") or closed_by)
            def _upd_dig() -> None:
                conn.execute(
                    "UPDATE artifacts SET body=?, producer_session=?, created_ts=? "
                    "WHERE scope_id=? AND step_id=0 AND attempt=1 AND name=? AND type='scope_digest'",
                    (digest_txt, dig_producer, now_dig, scope_id, f"scope_digest:{scope_id}"),
                )

            _db_write(conn, _upd_dig)
            exists = conn.execute(
                "SELECT 1 FROM artifacts WHERE scope_id=? AND name=? AND type='scope_digest' LIMIT 1",
                (scope_id, f"scope_digest:{scope_id}"),
            ).fetchone()
            if exists is None:
                rw = getattr(_bus, "_run_immediate", None)
                def _ins() -> None:
                    conn.execute(
                        "INSERT INTO artifacts (scope_id, step_id, attempt, name, type, body, meta_json, git_tree_sha, producer_session, created_ts) "
                        "VALUES (?, 0, 1, ?, 'scope_digest', ?, '{}', '', ?, ?)",
                        (scope_id, f"scope_digest:{scope_id}", digest_txt, dig_producer, now_dig),
                    )
                if callable(rw):
                    rw(conn, _ins)
                else:
                    _db_write(conn, _ins)
    _lp_after = _json_loads(scope_after.get("loop_spec_json"), {})
    space_path = str(_lp_after.get("space_path") or "").strip() if isinstance(_lp_after, dict) else ""
    deliverables = _collect_close_deliverables(conn, scope_id, _steps_in_scope(conn, scope_id), integration)
    receipt_verified = bool(res["verified"]) if ("verified" in res and res.get("verified") is not None) else True
    receipt = _baton_record_completion_receipt(
        conn,
        scope_after,
        scope_id,
        project_root=proj,
        space_path=space_path,
        deliverables=deliverables,
        integration=integration,
        verdict_text=verdict_text,
        closed_by=closed_by,
        verified=receipt_verified,
    )
    owner_sid = str(scope_after.get("owner_session") or "")
    close_mid = 0
    close_bseq = 0
    post_msg_fn = getattr(_bus, "post_msg", None)
    if owner_sid and callable(post_msg_fn):
        mref = post_msg_fn(
            conn,
            scope_id,
            sender_session="baton",
            sender_name=closed_by or "verifier",
            kind="info",
            body=summary_txt,
            to_session=owner_sid,
            audience="primary",
            parse_mentions=False,
        )
        close_mid, close_bseq = _unpack_msg_ref_local(mref)
    _hdr_parts = [f"scope={scope_id}"]
    if close_mid > 0:
        _hdr_parts.append(f"msg_id={close_mid}")
    _hdr_parts.extend(["final=1", "kind=scope_closed"])
    _ws_lines: list[str] = []
    if space_path:
        _ws_lines.append(f"Space path: {space_path}")
    if proj and proj != space_path:
        _ws_lines.append(f"Project root: {proj}")
    elif proj and not space_path:
        _ws_lines.append(f"Project root: {proj}")
    _anchor_root = space_path or proj
    if deliverables:
        _disp_deliv = [_anchor_deliverable_path(d, _anchor_root) for d in deliverables[:20]]
        _ws_lines.append("Deliverables: " + ", ".join(_disp_deliv))
    _ws_block = ("\n\n" + "\n".join(_ws_lines)) if _ws_lines else ""
    primary_message = (
        f"[System note: swarm {' '.join(_hdr_parts)}]\n"
        f"Swarm completed, verified, and closed.\n\n"
        f"Summary:\n{summary_txt}{_ws_block}\n\n"
        f"Receipt: completion-receipt.json (artifact #{int(receipt.get('receipt_artifact_id') or 0)})"
    )
    side_fx = _finalize_verified_close_side_effects(
        conn,
        scope_after,
        scope_id,
        ctx=ctx,
        project_root=proj,
        integration=integration,
        verified=verified,
        primary_message=primary_message,
        primary_by_session="baton",
        primary_ticket=close_mid,
        primary_board_seq=close_bseq,
    )
    primary_resumed = bool(side_fx.get("primary_resumed"))
    return {
        "ok": True,
        "action": "baton_verified_close",
        "scope_id": scope_id,
        "verified_step_id": int(verified_step_id),
        "covered_builder_step_ids": _covered_ids,
        "verifier_step_id": _verifier_sid,
        "msg_id": close_mid,
        "board_seq": close_bseq,
        "space_path": space_path,
        "project_root": proj,
        "deliverables": deliverables,
        "closed": True,
        "verified": verified,
        "closed_by": closed_by,
        "integration": integration,
        "completion_receipt": receipt,
        "receipt_artifact_id": int(receipt.get("receipt_artifact_id") or 0),
        "primary_resumed": primary_resumed,
        "turns_used": 3,
        "baton_engine": True,
        **({"campaign": campaign_res} if campaign_res else {}),
    }


# ---------------------------------------------------------------------------
# SILENT-04: autonomous multi-round campaigns
#
# ``hive_scope(action="campaign_next_epoch")`` lives in the tool layer, but the work it does
# is three bus primitives: ``epoch_close`` -> ``check_epoch_breakers`` -> (pause | ``epoch_start``).
# The outer loop calls those primitives directly, so a converged round rolls over into the next
# one without an operator turn or a coordinator prompt. Every helper here is defensive: the
# runner hook must never raise, and a scope with no campaign must behave exactly as before.
# ---------------------------------------------------------------------------

#: Event-ledger type recording what the loop did to a campaign round.
CAMPAIGN_ROUND_EVENT = "campaign_round_advanced"


def _campaign_epoch_row(conn: Any, campaign_id: str, epoch_num: int) -> dict | None:
    """Return the ``epochs`` row for *epoch_num*, or ``None`` when it never materialised."""
    if not campaign_id or int(epoch_num or 0) <= 0:
        return None
    try:
        row = conn.execute(
            "SELECT * FROM epochs WHERE campaign_id = ? AND epoch_num = ? LIMIT 1",
            (str(campaign_id), int(epoch_num)),
        ).fetchone()
    except Exception:
        return None
    return dict(row) if row is not None else None


#: A same-tick tie is only trusted for a step the current round can own (SILENT-04). ``time.time()``
#: can return the *same* value for tens of milliseconds (measured on this host: 2000 consecutive
#: reads were identical), so a lane submitted right after ``epoch_start`` ties with the epoch and a
#: strict ``ended_ts > started_ts`` test made the round fence flake. The tie is resolved by step
#: creation order instead of by clock: a step counts only if its id is newer than the last step any
#: round already consumed, which a *duplicate* hook call for the previous round's step never is.
_ROUND_TIE_SLACK_S = 0.1
_ROUND_ACCOUNTED_KV = "campaign_round_last_step"


def _campaign_round_accounted_step(conn: Any, scope_id: str) -> int:
    """Highest ``step_id`` a previous round already advanced on (0 when nothing was recorded)."""
    try:
        return int(_bus.runtime_kv_get(conn, scope_id, _ROUND_ACCOUNTED_KV, default=0) or 0)
    except Exception:
        return 0


def _campaign_round_mark_accounted(conn: Any, scope_id: str, steps: list[dict]) -> None:
    """Record the newest step this round consumed, so its duplicate hook calls stay no-ops."""
    ids = []
    for step in steps or []:
        try:
            ids.append(int(step.get("step_id") or 0))
        except (TypeError, ValueError):
            continue
    top = max([i for i in ids if i > 0] or [0])
    if top <= 0 or not str(scope_id or "").strip():
        return
    with contextlib.suppress(Exception):
        _bus.runtime_kv_set(conn, scope_id, _ROUND_ACCOUNTED_KV, top)


def _campaign_round_has_new_work(conn: Any, campaign_id: str, epoch_num: int, steps: list[dict], scope_id: str = "") -> bool:
    """True when this round's steps finished *after* the open epoch started.

    This is the loop's own idempotency fence: ``on_step_completed`` is reached more than once
    for the same terminal step (``subagent_stop`` and ``hive_submit`` both land here), so a
    round may be closed and advanced exactly once. An epoch that is already closed, or one
    whose steps all ended before it started, has been accounted for already.
    """
    row = _campaign_epoch_row(conn, campaign_id, epoch_num)
    if row is None:
        return True  # epoch 0 -> ``epoch_start`` still has to open round 1
    if str(row.get("state") or "active").strip().lower() != "active":
        return False
    started = float(row.get("started_ts") or 0.0)
    if started <= 0.0:
        return True
    accounted = _campaign_round_accounted_step(conn, str(scope_id or row.get("scope_id") or ""))
    for step in steps or []:
        try:
            ended = float(step.get("ended_ts") or 0.0)
            step_id = int(step.get("step_id") or 0)
        except (TypeError, ValueError):
            continue
        if ended > started:
            return True
        # Same clock tick as the epoch start: only a step this round can own counts.
        if step_id > accounted and (ended + _ROUND_TIE_SLACK_S) >= started:
            return True
    return False


def _campaign_round_gap(conn: Any, scope_id: str, steps: list[dict]) -> str:
    """Convergence probe: ``""`` when the round converged, else the reason it has not."""
    for step in steps or []:
        label = str(step.get("lane_key") or step.get("name") or step.get("step_id") or "")
        if _has_open_escalation(step):
            return f"open escalation on {label}"
        state = str(step.get("status") or "").strip().lower()
        if state not in ("done", "skipped"):
            return f"{label} is {state or 'unknown'}"
        if state == "skipped" or is_coordinator_role(str(step.get("role_profile") or "")):
            continue
        gate = getattr(_bus, "gate_eval", None)
        if not callable(gate):
            continue
        try:
            checked = gate(conn, scope_id, int(step.get("step_id") or 0)) or {}
        except Exception as exc:
            logger.debug("campaign gate_eval skipped for step %s: %s", step.get("step_id"), exc)
            continue
        if not checked.get("ok"):
            return f"{label} unverified"
    return ""


def _campaign_round_digest(
    conn: Any,
    camp: dict,
    *,
    epoch_num: int,
    next_epoch: int,
    headline: str,
    reason: str = "",
    scope_digest: str = "",
) -> str:
    """Compose the ``morning_digest`` an operator reads after an autonomous round."""
    cid = str(camp.get("campaign_id") or "")
    goal = _clip(str(camp.get("goal") or ""), 300)
    max_ep = int(camp.get("max_epochs") or 0)
    cap_label = "unlimited" if max_ep <= 0 else str(max_ep)
    total_cost = float(camp.get("total_cost_usd") or 0.0)
    max_cost = float(camp.get("max_cost_usd") or 0.0)
    if max_cost > 0:
        cost_line = f"- **Cost:** ${total_cost:.2f} / ${max_cost:.2f}"
    elif total_cost > 0:
        cost_line = f"- **Cost:** ${total_cost:.2f}"
    else:
        cost_line = "- **Cost:** unpriced"
    lines = [
        f"# Campaign round {max(1, int(epoch_num or 0))} — {goal or cid}",
        f"- **Campaign:** `{cid}` | **Mode:** `{camp.get('mode') or 'bounded'}` | "
        f"**Epochs:** {max(0, int(epoch_num or 0))} / {cap_label}",
        cost_line,
        f"- **Outcome:** {headline}" + (f" — {_clip(str(reason), 400)}" if reason else ""),
    ]
    if int(next_epoch or 0) > int(epoch_num or 0):
        lines.append(f"- **Next round:** epoch {int(next_epoch)} started automatically by the outer loop.")
    bl_fn = getattr(_bus, "backlog_list", None)
    if callable(bl_fn):
        pending: list[dict] = []
        with contextlib.suppress(Exception):
            pending = [b for b in (bl_fn(conn, cid, status="pending", limit=6) or []) if isinstance(b, dict)]
        titles = [str(b.get("title") or "")[:120] for b in pending if b.get("title")]
        if titles:
            lines.append("- **Backlog:** " + "; ".join(titles))
    if scope_digest:
        lines.extend(["", "## Round digest", _clip(str(scope_digest), 2000)])
    return _clip("\n".join(lines), 4000)


def _finite_number(val: Any) -> float | None:
    """Return finite float value (excluding bools), else ``None``."""
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _campaign_backlog_batch_size(camp: dict) -> int:
    tm = camp.get("target_metric") if isinstance(camp.get("target_metric"), dict) else {}
    try:
        n = int(tm.get("epoch_batch_size") or tm.get("batch_size") or 1)
    except (TypeError, ValueError):
        n = 1
    return max(1, min(n, 10))


def _campaign_round_steps(conn: Any, scope_id: str, steps: list[dict], ep_row: dict | None) -> list[dict]:
    """Return steps belonging to the current epoch so telemetry never bleeds across rounds."""
    all_steps = [s for s in (steps or []) if isinstance(s, dict)]
    if not all_steps:
        return []
    accounted = _campaign_round_accounted_step(conn, scope_id)
    if accounted > 0:
        fresh = [s for s in all_steps if int(s.get("step_id") or 0) > accounted]
        if fresh:
            return fresh
    started = float((ep_row or {}).get("started_ts") or 0.0)
    if started > 0.0:
        by_ts = [s for s in all_steps if (float(s.get("ended_ts") or 0.0) + _ROUND_TIE_SLACK_S) >= started]
        if by_ts:
            return by_ts
    return all_steps


def _collect_campaign_epoch_telemetry(
    conn: Any,
    scope: dict,
    scope_id: str,
    cid: str,
    cur_ep: int,
    steps: list[dict],
    *,
    ep_row: dict | None = None,
    integration: dict[str, Any] | None = None,
    camp: dict | None = None,
) -> dict[str, Any]:
    """Extract real epoch delta telemetry for ``epoch_close`` breakers (cost, files, errors, metric, sha)."""
    fresh_scope = (_bus.scope_get(conn, scope_id) if hasattr(_bus, "scope_get") else None) or scope or {}
    root_id = str(fresh_scope.get("root_swarm_id") or scope_id)
    round_steps = _campaign_round_steps(conn, scope_id, steps, ep_row)
    round_step_ids = {int(s.get("step_id") or 0) for s in round_steps if int(s.get("step_id") or 0) > 0}
    integ = integration if isinstance(integration, dict) else {}

    # 1. Incremental cost_usd for this epoch (avoid double-counting cumulative scope spend).
    bud_cost = 0.0
    bbs_fn = getattr(_bus, "build_budget_summary", None)
    if callable(bbs_fn):
        with contextlib.suppress(Exception):
            bs = bbs_fn(fresh_scope) or {}
            bud_cost = float(((bs.get("usage") or {}) if isinstance(bs, dict) else {}).get("cost_usd") or 0.0)
    fx_cost = 0.0
    fx_fn = getattr(_bus, "finops_scope_report", None)
    if callable(fx_fn):
        with contextlib.suppress(Exception):
            fx = fx_fn(conn, scope_id) or {}
            fx_tot = (fx.get("totals") or {}) if isinstance(fx, dict) else {}
            rep_c = float(fx_tot.get("reported_cost_usd") or 0.0)
            est_c = float(fx_tot.get("estimated_api_equiv_usd") or 0.0)
            fx_cost = rep_c if rep_c > 0.0 else est_c
    scope_cum_cost = max(0.0, bud_cost, fx_cost)
    same_scope_prior_cost = 0.0
    with contextlib.suppress(Exception):
        row_c = conn.execute(
            "SELECT COALESCE(SUM(cost_usd), 0.0) AS total FROM epochs "
            "WHERE campaign_id = ? AND scope_id = ? AND epoch_num < ?",
            (str(cid), str(scope_id), int(cur_ep)),
        ).fetchone()
        if row_c is not None:
            same_scope_prior_cost = max(0.0, float(row_c["total"] or 0.0))
    ep_cost = round(max(0.0, scope_cum_cost - same_scope_prior_cost), 6)

    # 2. Clean files_changed for this round (no allowed_paths, no internal/scratch).
    files_changed: list[str] = []

    def _add_file(val: Any) -> None:
        s = str(val or "").strip()
        if _is_internal_or_scratch_deliverable(s):
            return
        if s not in files_changed:
            files_changed.append(s)

    for k in ("changed_files", "files", "landed_files", "deliverables"):
        vals = integ.get(k)
        if isinstance(vals, (list, tuple)):
            for item in vals:
                _add_file(item)
    for st in round_steps:
        pkt = _json_loads(st.get("work_packet_json"), {})
        if not isinstance(pkt, dict):
            continue
        for k in ("files_changed", "deliverables"):
            vals = pkt.get(k)
            if isinstance(vals, (list, tuple)):
                for item in vals:
                    _add_file(item)

    # 3. error_signature (packets, FAIL verdicts, or integration errors).
    error_sig = str(integ.get("error_signature") or integ.get("apply_error") or "").strip()
    if not error_sig:
        for st in reversed(round_steps):
            pkt = _json_loads(st.get("work_packet_json"), {})
            if not isinstance(pkt, dict):
                continue
            cand = str(
                pkt.get("error_signature")
                or pkt.get("blocker")
                or pkt.get("last_failure")
                or pkt.get("blocked_reason")
                or ""
            ).strip()
            if cand:
                error_sig = cand
                break

    # 4. metric_value (prefer explicit campaign target_metric.key, then metric_value / score).
    metric_keys: list[str] = []
    tm = (camp or {}).get("target_metric") if isinstance((camp or {}).get("target_metric"), dict) else {}
    t_key = str(tm.get("key") or tm.get("metric") or "").strip()
    if t_key:
        metric_keys.append(t_key)
    for k in ("metric_value", "target_metric_value", "score", "metric"):
        if k not in metric_keys:
            metric_keys.append(k)

    def _extract_metric(obj: Any) -> float | None:
        if not isinstance(obj, dict):
            return None
        for mk in metric_keys:
            if mk in obj:
                fv = _finite_number(obj.get(mk))
                if fv is not None:
                    return fv
        for nested_k in ("verdict_data", "structured_output"):
            nested = obj.get(nested_k)
            if isinstance(nested, dict):
                fv = _extract_metric(nested)
                if fv is not None:
                    return fv
        return None

    metric_val: float | None = None
    if round_step_ids and conn is not None:
        ph = ",".join("?" * len(round_step_ids))
        with contextlib.suppress(Exception):
            art_rows = conn.execute(
                f"SELECT type, meta_json FROM artifacts WHERE scope_id = ? AND step_id IN ({ph}) "
                "AND type IN ('verdict', 'report', 'output', 'evidence') ORDER BY id DESC",
                (scope_id, *sorted(round_step_ids)),
            ).fetchall()
            for ar in art_rows:
                meta = _json_loads(ar["meta_json"], {})
                if not isinstance(meta, dict):
                    continue
                if metric_val is None:
                    mv = _extract_metric(meta)
                    if mv is not None:
                        metric_val = mv
                if not error_sig and str(ar["type"] or "").lower() == "verdict":
                    vd = meta.get("verdict_data") if isinstance(meta.get("verdict_data"), dict) else {}
                    v_str = str(meta.get("verdict") or "").strip().upper()
                    es_cand = str(vd.get("error_signature") or meta.get("error_signature") or "").strip()
                    if not es_cand and v_str == "FAIL":
                        es_cand = str(vd.get("falsifier") or meta.get("falsifier") or "").strip()
                    if es_cand:
                        error_sig = es_cand
                if metric_val is not None and error_sig:
                    break
    if metric_val is None:
        for st in reversed(round_steps):
            pkt = _json_loads(st.get("work_packet_json"), {})
            mv = _extract_metric(pkt)
            if mv is not None:
                metric_val = mv
                break

    # 5. end_sha (integration SHA, runtime_kv landed_sha, or latest round delta git_tree_sha).
    end_sha = str(
        integ.get("landed_sha")
        or integ.get("head_sha")
        or integ.get("commit_sha")
        or integ.get("merge_sha")
        or ""
    ).strip()
    if not end_sha:
        kv_get = getattr(_bus, "runtime_kv_get", None)
        if callable(kv_get):
            with contextlib.suppress(Exception):
                kv_sha = kv_get(conn, root_id, "landed_sha", default="")
                if isinstance(kv_sha, str) and kv_sha.strip():
                    end_sha = kv_sha.strip()
    if not end_sha and round_step_ids and conn is not None:
        ph = ",".join("?" * len(round_step_ids))
        with contextlib.suppress(Exception):
            d_row = conn.execute(
                f"SELECT git_tree_sha FROM artifacts WHERE scope_id = ? AND step_id IN ({ph}) "
                "AND type = 'delta' AND git_tree_sha != '' ORDER BY id DESC LIMIT 1",
                (scope_id, *sorted(round_step_ids)),
            ).fetchone()
            if d_row is not None and d_row["git_tree_sha"]:
                end_sha = str(d_row["git_tree_sha"]).strip()

    return {
        "cost_usd": ep_cost,
        "files_changed": sorted(dict.fromkeys(files_changed)),
        "error_signature": error_sig[:240],
        "metric_value": metric_val,
        "end_sha": end_sha[:64],
    }


def _campaign_complete_active_backlog(conn: Any, cid: str, cur_ep: int) -> None:
    """Mark active backlog items assigned to epochs <= ``cur_ep`` as ``done`` after convergence."""
    bl_list = getattr(_bus, "backlog_list", None)
    bl_upd = getattr(_bus, "backlog_update", None)
    if not (callable(bl_list) and callable(bl_upd) and cid):
        return
    with contextlib.suppress(Exception):
        for item in bl_list(conn, cid, status="active", limit=50) or []:
            if not isinstance(item, dict):
                continue
            item_ep = int(item.get("epoch_num") or 0)
            if item_ep <= 0 or item_ep <= int(cur_ep):
                bl_upd(
                    conn,
                    backlog_item_id=int(item["id"]),
                    status="done",
                    epoch_num=int(cur_ep),
                )


def _campaign_round_complete(
    ctx: Any,
    conn: Any,
    scope: dict,
    steps: list[dict],
    *,
    scope_digest: str = "",
    integration: dict[str, Any] | None = None,
) -> dict | None:
    """SILENT-04: advance an ACTIVE campaign one round once this round converged.

    Mirrors ``hive_scope(action="campaign_next_epoch")``: close the round's epoch with real
    telemetry, evaluate deterministic circuit breakers (plus cost and epoch caps), then either
    stop the campaign with a stored ``morning_digest`` (+ ``pause_reason`` when paused) or open
    the next epoch, pop pending backlog items to ``active``, rotate ``capsule_text``, auto-retire
    settled waiting seats to ``dormant``, and wake ``@coordinator`` / owner with the explicit slice.

    Returns ``None`` for a scope with no active campaign, which is every single-round scope -
    those keep the pre-SILENT-04 code path byte for byte.
    """
    scope_id = str(scope.get("scope_id") or "")
    camp_for = getattr(_bus, "campaign_for_scope", None)
    if not scope_id or not callable(camp_for):
        return None
    camp = camp_for(conn, scope_id) or {}
    if not isinstance(camp, dict) or not camp:
        return None
    if str(camp.get("state") or "").strip().lower() != "active":
        return None
    cid = str(camp.get("campaign_id") or "").strip()
    if not cid:
        return None
    owner_scope = str(camp.get("scope_id") or "").strip()
    if owner_scope and owner_scope != scope_id:
        # The campaign belongs to another scope in this tree; that scope's own round closes it.
        return None
    cur_ep = int(camp.get("current_epoch") or 0)
    if not _campaign_round_has_new_work(conn, cid, cur_ep, steps, scope_id):
        return {"ok": True, "action": "campaign_round_already_advanced", "campaign_id": cid, "epoch": cur_ep}
    gap = _campaign_round_gap(conn, scope_id, steps)
    if gap:
        # Not converged (open escalation / unverified lane): the campaign keeps its state and the
        # normal retry/verify flow owns the round. Nothing is written.
        return {"ok": True, "action": "campaign_round_waiting", "campaign_id": cid, "epoch": cur_ep, "reason": gap}

    if not scope_digest:
        with contextlib.suppress(Exception):
            scope_digest = _compile_scope_digest(conn, scope, steps)

    ep_row = _campaign_epoch_row(conn, cid, cur_ep)
    telemetry = _collect_campaign_epoch_telemetry(
        conn,
        scope,
        scope_id,
        cid,
        cur_ep,
        steps,
        ep_row=ep_row,
        integration=integration,
        camp=camp,
    )

    ep_close = getattr(_bus, "epoch_close", None)
    if callable(ep_close):
        with contextlib.suppress(Exception):
            ep_close(
                conn,
                cid,
                cur_ep,
                state="passed",
                outcome="round_complete",
                metric_value=telemetry["metric_value"],
                cost_usd=telemetry["cost_usd"],
                files_changed=telemetry["files_changed"],
                error_signature=telemetry["error_signature"],
                end_sha=telemetry["end_sha"],
                summary=_clip(str(scope_digest or "Round completed."), 2000),
            )
    _campaign_complete_active_backlog(conn, cid, cur_ep)

    closed = getattr(_bus, "campaign_get", None)
    fresh = closed(conn, cid) if callable(closed) else None
    camp_now = fresh if isinstance(fresh, dict) and fresh else camp
    total_cost = float(camp_now.get("total_cost_usd") or 0.0)
    max_cost = float(camp_now.get("max_cost_usd") or 0.0)
    max_ep = int(camp_now.get("max_epochs") or 0)

    breakers: list[str] = []
    brk: dict = {}
    brk_fn = getattr(_bus, "check_epoch_breakers", None)
    if callable(brk_fn):
        with contextlib.suppress(Exception):
            brk = brk_fn(conn, cid) or {}
    with contextlib.suppress(Exception):
        breakers.extend(str(x) for x in (brk.get("breakers") or []) if str(x))
    cap_state = ""
    if max_cost > 0 and total_cost >= max_cost:
        breakers.append("cost_cap")
        cap_state = "paused"
    if max_ep > 0 and cur_ep >= max_ep:
        breakers.append("epoch_cap")
        cap_state = cap_state or "completed"
    breakers = list(dict.fromkeys(breakers))
    next_ep = cur_ep + 1
    upd = getattr(_bus, "campaign_update", None)

    if breakers:
        state = cap_state or str((brk or {}).get("recommended_state") or "").strip().lower()
        if state not in ("paused", "completed", "converged", "cancelled"):
            state = "paused"
        reason = ", ".join(breakers)
        digest = _campaign_round_digest(
            conn, camp_now,
            epoch_num=cur_ep, next_epoch=cur_ep,
            headline=f"round converged; campaign {state} ({reason})",
            reason=reason, scope_digest=scope_digest,
        )
        if callable(upd):
            upd_kw: dict[str, Any] = {"state": state, "morning_digest": digest}
            if state == "paused":
                upd_kw["pause_reason"] = reason
            with contextlib.suppress(Exception):
                upd(conn, cid, **upd_kw)
        _campaign_round_mark_accounted(conn, scope_id, steps)
        _notify_parent(ctx, scope, digest)
        signal_board_event()
        return {
            "ok": True,
            "action": "campaign_round_stopped",
            "campaign_id": cid,
            "epoch": cur_ep,
            "state": state,
            "breakers": breakers,
            **({"pause_reason": reason} if state == "paused" else {}),
            "digest": digest,
        }

    # Auto-retire settled waiting seats to dormant across wave/epoch transitions.
    with contextlib.suppress(Exception):
        _auto_retire_settled_waiting_seats(
            conn,
            scope_id,
            target_state="dormant",
            preserve_warm_judges=True,
        )

    digest = _campaign_round_digest(
        conn, camp_now,
        epoch_num=cur_ep, next_epoch=next_ep,
        headline="round converged; advancing to the next epoch",
        scope_digest=scope_digest,
    )
    ep_start = getattr(_bus, "epoch_start", None)
    started: dict = {}
    if callable(ep_start):
        with contextlib.suppress(Exception):
            started = ep_start(
                conn, cid,
                scope_id=scope_id,
                coordinator_session=str(scope.get("owner_session") or ""),
            ) or {}
    next_ep = int((started or {}).get("epoch_num") or next_ep)

    # Pop top pending backlog slice(s) and transition them to 'active' for the new epoch.
    activated_backlog: list[dict[str, Any]] = []
    bl_list = getattr(_bus, "backlog_list", None)
    bl_upd = getattr(_bus, "backlog_update", None)
    if callable(bl_list) and callable(bl_upd):
        with contextlib.suppress(Exception):
            batch_sz = _campaign_backlog_batch_size(camp_now)
            for item in bl_list(conn, cid, status="pending", limit=batch_sz) or []:
                if not isinstance(item, dict) or not item.get("id"):
                    continue
                ures = bl_upd(
                    conn,
                    backlog_item_id=int(item["id"]),
                    status="active",
                    epoch_num=next_ep,
                    meta_patch={"activated_epoch": next_ep, "scope_id": scope_id},
                )
                act_item = ures.get("item") if isinstance(ures, dict) and isinstance(ures.get("item"), dict) else item
                activated_backlog.append(act_item)

    # Rebuild rotated epoch capsule AFTER epoch_start + backlog_update so epoch & queue match reality.
    rotated_capsule = ""
    cap_fn = getattr(_bus, "build_epoch_capsule", None)
    if callable(cap_fn):
        with contextlib.suppress(Exception):
            rotated_capsule = str(cap_fn(conn, cid) or "")

    if callable(upd):
        upd_fields: dict[str, Any] = {"morning_digest": digest}
        if rotated_capsule:
            upd_fields["capsule_text"] = rotated_capsule
        with contextlib.suppress(Exception):
            upd(conn, cid, **upd_fields)
    _campaign_round_mark_accounted(conn, scope_id, steps)

    # Wake live @coordinator (or owner when no coordinator exists) with explicit slice + rotated capsule.
    coord_cs = ""
    with contextlib.suppress(Exception):
        coord_r = conn.execute(
            "SELECT child_session FROM roster WHERE scope_id = ? "
            "AND LOWER(role_profile) IN ('coordinator', 'lead') AND state != 'retired' "
            "ORDER BY (state IN ('active','standby','waiting')) DESC, started_ts DESC LIMIT 1",
            (scope_id,),
        ).fetchone()
        if coord_r is not None and coord_r["child_session"]:
            coord_cs = str(coord_r["child_session"])

    wake_target = coord_cs or str(scope.get("owner_session") or "")
    wake_aud = "coordinator" if coord_cs else "primary"
    slice_lines: list[str] = []
    for bi in activated_backlog:
        fh = ", ".join(str(x) for x in (bi.get("files_hint") or [])[:6])
        desc = _clip(str(bi.get("description") or ""), 200)
        line = f"- #{bi.get('id')}: {str(bi.get('title') or '').strip()}"
        if desc:
            line += f" — {desc}"
        if fh:
            line += f" [files: {fh}]"
        slice_lines.append(line)
    msg_parts = [f"[Campaign epoch {cur_ep} -> {next_ep} ({cid})]"]
    if slice_lines:
        msg_parts.append("Activated backlog slice:\n" + "\n".join(slice_lines))
    else:
        msg_parts.append("No pending backlog items remain; replenish backlog or close the campaign.")
    if rotated_capsule:
        msg_parts.append(rotated_capsule)
    rollover_msg = "\n\n".join(msg_parts)

    coordinator_woken = False
    if wake_target and (coord_cs or activated_backlog):
        with contextlib.suppress(Exception):
            wres = notify_owner_or_wake(
                conn,
                str(scope.get("root_swarm_id") or scope_id),
                scope_id,
                wake_target,
                rollover_msg,
                ctx=ctx,
                audience=wake_aud,
                by_session="outer_loop",
                bypass_dedup=True,
            )
            coordinator_woken = bool(
                isinstance(wres, dict) and (wres.get("woke") or wres.get("steered") or wres.get("queued"))
            )

    ev_add = getattr(_bus, "event_append", None)
    if callable(ev_add):
        with contextlib.suppress(Exception):
            ev_add(
                conn, scope_id, CAMPAIGN_ROUND_EVENT,
                epoch_num=cur_ep, actor="outer_loop",
                payload={
                    "campaign_id": cid,
                    "closed_epoch": cur_ep,
                    "next_epoch": next_ep,
                    "activated_backlog_ids": [int(b.get("id") or 0) for b in activated_backlog if b.get("id")],
                    "capsule_chars": len(rotated_capsule),
                    "coordinator_woken": coordinator_woken,
                },
            )
    _notify_parent(ctx, scope, digest)
    signal_board_event()
    return {
        "ok": True,
        "action": "campaign_round_advanced",
        "campaign_id": cid,
        "epoch": cur_ep,
        "next_epoch": next_ep,
        "state": "active",
        "activated_backlog": activated_backlog,
        "capsule": rotated_capsule,
        "coordinator_woken": coordinator_woken,
        "digest": digest,
    }


def _sync_baton_module() -> Any:
    """Lazy ``_runner.sync_baton`` (sync in-tool baton) in package or bare load mode."""
    try:
        from . import sync_baton as _sb  # type: ignore[attr-defined]

        return _sb
    except Exception:
        pass
    try:
        from _runner import sync_baton as _sb  # type: ignore[no-redef]

        return _sb
    except Exception:
        return None


def _notify_sync_wait(scope_id: str = "", *, reason: str = "") -> None:
    sb = _sync_baton_module()
    fn = getattr(sb, "notify_scope_state_changed", None) if sb is not None else None
    if callable(fn):
        with contextlib.suppress(Exception):
            fn(str(scope_id or ""), reason=str(reason or ""))


def _sync_wait_active(scope_id: str = "") -> bool:
    sb = _sync_baton_module()
    fn = getattr(sb, "sync_wait_active", None) if sb is not None else None
    if callable(fn):
        with contextlib.suppress(Exception):
            return bool(fn(str(scope_id or "")))
    return False


def _parallel_verify_module() -> Any:
    """Lazy ``_runner.parallel_verify`` seam in package or bare load mode."""
    import importlib

    pkg = __package__ or ""
    if pkg:
        with contextlib.suppress(Exception):
            return importlib.import_module(".parallel_verify", pkg)
    with contextlib.suppress(Exception):
        return importlib.import_module("_runner.parallel_verify")
    return None


def _precompute_verifier_bundle(
    ctx: Any,
    conn: Any,
    scope: dict,
    scope_id: str,
    target: dict,
    builders: list[dict],
) -> dict[str, Any]:
    """Pod B seam: deterministic Python pre-execution bundle before waking @verifier.

    Fail-safe: returns ``{}`` when ``_runner/parallel_verify.py`` is absent or any step
    fails. When present the returned dict carries ``bundle`` and JSON-safe ``fields``.
    """
    try:
        pv = _parallel_verify_module()
        if pv is None:
            return {}
        fn = getattr(pv, "precompute_verify_bundle", None)
        if not callable(fn):
            return {}
        spec_step = None
        spec_id = 0
        sb = _sync_baton_module()
        resolve = getattr(sb, "parallel_verify_spec_step_id", None) if sb is not None else None
        if callable(resolve):
            with contextlib.suppress(Exception):
                spec_id = int(resolve(conn, scope_id) or 0)
        if spec_id > 0:
            spec_step = _step_fetch(conn, scope_id, spec_id)
        try:
            bundle = fn(conn, scope, scope_id, target, builders=builders, spec_step=spec_step)
        except TypeError:
            bundle = fn(conn, scope, scope_id, target, builders=builders)
        if bundle is None:
            return {}
        fields: dict[str, Any] = {}
        to_fields = getattr(pv, "bundle_to_packet_fields", None)
        if callable(to_fields):
            with contextlib.suppress(Exception):
                raw_fields = to_fields(bundle)
                if isinstance(raw_fields, dict):
                    fields = raw_fields
        return {"bundle": bundle, "fields": fields}
    except Exception as exc:  # noqa: BLE001 - seam must never break verifier dispatch
        logger.debug("parallel_verify precompute seam skipped (%s): %s", scope_id, exc)
        return {}


def _on_step_completed_impl(ctx: Any, conn: Any, scope_id: str, step_id: int) -> dict:
    """Deterministic Python outer loop driven by subagent_stop / hive_submit."""
    scope = _bus.scope_get(conn, scope_id)
    if not scope:
        return {"ok": False, "error": f"scope {scope_id!r} not found"}
    sc_state = str(scope.get("state") or "").strip().lower()
    if sc_state in ("closed", "closing", "cancelled", "canceled", "retired") or scope.get("closed_ts"):
        return {"ok": True, "action": "noop", "reason": "scope_cancelled" if sc_state in ("cancelled", "canceled", "retired") else "scope_closed"}

    step = _step_fetch(conn, scope_id, step_id)
    if not step:
        return {"ok": False, "error": f"step {step_id} not found"}

    # v0.31 Wave 1A: an explicitly user-stopped scope must NEVER retry, freeze-escalate, or wake Primary.
    if _scope_user_stopped(conn, scope, scope_id):
        return {
            "ok": True,
            "action": "noop",
            "reason": "scope_stopped_by_user",
            "scope_id": scope_id,
            "step_id": int(step_id),
        }

    # TOPO-07: a parked step — or any step of a suspended scope — is not driven by the runner.
    # Nothing is retried, auto-chained, escalated or closed until a resume lands in SQLite.
    # Scope-level precedence is decided from the scope row this call already fetched, so a step
    # that is *also* parked can never report ``step_paused`` for a suspended scope, whatever order
    # the caller persisted its suspension flag in.
    if _scope_suspended(conn, scope, scope_id):
        return {"ok": True, "action": "noop", "reason": "scope_paused", "scope_id": scope_id, "step_id": int(step_id)}
    paused_fn = getattr(_bus, "step_is_paused", None)
    if callable(paused_fn) and paused_fn(step):
        return {"ok": True, "action": "noop", "reason": "step_paused", "scope_id": scope_id, "step_id": int(step_id)}

    # Wave 28.9B: keep topology selection, canonical plan and CriticalSteps telemetry current
    # on every outer-loop transition (fail-safe: telemetry must never break the runner).
    topo_state: dict[str, Any] = {}
    with contextlib.suppress(Exception):
        topo_state = record_topology_telemetry(conn, scope, _steps_in_scope(conn, scope_id), ctx=ctx)

    # 0a. Level-3 closure: answer a Primary-rung question from prior context when the Primary has
    # no active turn; only genuine ambiguity mints a level-4 decision card with a recommended default.
    arb_fn = getattr(_bus, "arbitrate_open_level3_questions", None)
    if callable(arb_fn):
        arb: dict = {}
        with contextlib.suppress(Exception):
            arb = arb_fn(conn, scope_id, primary_turn=_primary_turn_fn(ctx),
                         primary_busy=_primary_busy(ctx, scope), owner_session=str(scope.get("owner_session") or ""))
        ans_raw = arb.get("answered") if isinstance(arb, dict) else None
        ans = ans_raw if isinstance(ans_raw, dict) else {}
        if ans.get("wake_session"):
            notify_owner_or_wake(
                conn, str(scope.get("root_swarm_id") or scope_id), scope_id, str(ans["wake_session"]),
                f"[Arbitration] {ans.get('answer') or ''}"[:1200], ctx=ctx, audience="coordinator",
                by_session=str(scope.get("owner_session") or ""), step_id=int(ans.get("step_id") or 0),
            )

    tier = str(scope.get("tier") or "B").upper()
    role = str(step.get("role_profile") or "coder")
    status = str(step.get("status") or "")
    attempt = max(1, int(step.get("attempt") or 1))
    packet = _json_loads(step.get("work_packet_json"), {})
    step_prof = resolve_role_profile(role)
    eff_step = resolve_effective_write_policy(
        step_prof,
        allowed_paths=packet.get("allowed_paths"),
        read_only=packet.get("read_only"),
    )

    # Wave 29.3 mid-flight promotion safety net: structural blocker in a Primary-direct graph
    # promotes the scope by spawning @coordinator with NOTES.md + blocker state.
    promo = _maybe_promote_on_step_friction(ctx, conn, scope, step, status=status, packet=packet)
    if promo is not None:
        return _with_topology_result(promo, topo_state)

    # Harvest worktree deliverables (skip cancelled steps so user stops never trigger post-stop integration).
    if status in ("done", "failed", "blocked", "waiting", "skipped"):
        wt_p = str(packet.get("worktree_path") or "").strip()
        if not wt_p and step.get("child_session"):
            m_wt = _bus.member_row(conn, scope_id, str(step["child_session"]))
            wt_p = str((m_wt or {}).get("worktree_path") or "").strip()
        if wt_p and os.path.isdir(wt_p):
            lp_sc = _json_loads(scope.get("loop_spec_json"), {})
            proj_hb = str(
                packet.get("project_root")
                or (lp_sc.get("project_root") or lp_sc.get("cwd") or "" if isinstance(lp_sc, dict) else "")
                or ""
            ).strip()
            lane_hb = str(step.get("lane_key") or step.get("name") or f"step-{step_id}")
            with contextlib.suppress(Exception):
                collect_worktree_handback_files(
                    conn,
                    scope_id,
                    int(step_id),
                    lane_hb,
                    wt_p,
                    float(step.get("started_ts") or 0.0),
                    project_root=proj_hb,
                    base_sha=str(packet.get("base_sha") or ""),
                )

    # 0. Zero-token declarative cyclic edge router
    edge_fn = getattr(_bus, "evaluate_step_edges", None)
    if callable(edge_fn) and status in ("done", "failed", "blocked", "waiting"):
        tr: dict[str, Any] | None = None
        with contextlib.suppress(Exception):
            tr = edge_fn(conn, scope_id, int(step_id), status, metric_value=packet.get("metric_value"))
        if isinstance(tr, dict) and tr.get("matched", True):
            tr_act = str(tr.get("action") or "").strip().lower()
            if tr_act == "warm_reassign":
                raw_tgt = str(tr.get("target_member") or tr.get("target") or "").strip()
                if not raw_tgt or raw_tgt.lower() == "self":
                    tgt_member = str(step.get("lane_key") or step.get("name") or "").strip()
                else:
                    tgt_member = raw_tgt.lstrip("@").strip()
                brief_txt = str(tr.get("brief") or packet.get("objective") or f"Cyclic edge transition from step #{step_id}").strip()
                reassign_fn = getattr(_bus, "step_reassign_warm", None)
                if tgt_member and callable(reassign_fn):
                    r_res = reassign_fn(conn, scope_id, tgt_member, brief_txt, role_profile=str(tr.get("role_profile") or ""))
                    if isinstance(r_res, dict) and r_res.get("ok"):
                        new_sid = int(r_res["step_id"])
                        cs = str(r_res["child_session"])
                        _db_write(
                            conn,
                            lambda: conn.execute(
                                "UPDATE roster SET state = 'waiting' WHERE scope_id = ? AND child_session = ? AND state = 'active'",
                                (scope_id, cs),
                            ),
                        )
                        wres = wake_teammate(
                            str(scope.get("root_swarm_id") or scope_id),
                            scope_id,
                            cs,
                            f"Cyclic edge #{step_id} -> #{new_sid}: {brief_txt}",
                            ctx=ctx,
                            conn=conn,
                            by_session="cyclic_edge",
                            reason="reassigned",
                            step_id=new_sid,
                            bypass_breaker=True,
                        )
                        if isinstance(wres, dict) and not wres.get("ok"):
                            _db_write(
                                conn,
                                lambda: conn.execute(
                                    "UPDATE steps SET status = 'pending', child_session = NULL WHERE scope_id = ? AND step_id = ?",
                                    (scope_id, new_sid),
                                ),
                            )
                            return {
                                "ok": False,
                                "action": "cyclic_edge_wake_failed",
                                "scope_id": scope_id,
                                "from_step_id": int(step_id),
                                "step_id": new_sid,
                                "error": str(wres.get("error") or "wake_failed")[:200],
                            }
                        return {
                            "ok": True,
                            "action": "cyclic_edge_reassigned",
                            "scope_id": scope_id,
                            "from_step_id": int(step_id),
                            "step_id": new_sid,
                            "target_member": tgt_member,
                        }
            elif tr_act == "trigger_step":
                tgt_sid = 0
                raw_step_ref = tr.get("target_step_id")
                if raw_step_ref in (None, "", 0, "0"):
                    raw_step_ref = tr.get("target")
                if isinstance(raw_step_ref, int):
                    tgt_sid = raw_step_ref
                elif raw_step_ref is not None:
                    s_ref = str(raw_step_ref).strip().lstrip("#")
                    if s_ref.lower().startswith("step:"):
                        s_ref = s_ref[5:].strip()
                    if s_ref.isdigit():
                        tgt_sid = int(s_ref)
                    elif s_ref:
                        clean_lbl = s_ref.lstrip("@").strip()
                        row_t = conn.execute(
                            "SELECT step_id FROM steps WHERE scope_id = ? "
                            "AND (LOWER(lane_key) = LOWER(?) OR LOWER(name) = LOWER(?)) "
                            "ORDER BY (status = 'pending') DESC, step_id DESC LIMIT 1",
                            (scope_id, clean_lbl, clean_lbl),
                        ).fetchone()
                        if row_t is not None:
                            tgt_sid = int(row_t["step_id"] or 0)
                if tgt_sid > 0:
                    sp_res = spawn_step(ctx, conn, scope_id, tgt_sid)
                    return {
                        "ok": True,
                        "action": "cyclic_edge_triggered",
                        "scope_id": scope_id,
                        "from_step_id": int(step_id),
                        "target_step_id": tgt_sid,
                        "spawn": sp_res,
                    }
            elif tr_act == "escalate_coordinator":
                coord_r = conn.execute(
                    "SELECT child_session FROM roster WHERE scope_id = ? AND LOWER(role_profile) IN ('coordinator', 'lead') AND state != 'retired' "
                    "ORDER BY (state IN ('active','standby','waiting')) DESC, started_ts DESC LIMIT 1",
                    (scope_id,),
                ).fetchone()
                esc_tgt = str(coord_r["child_session"]) if coord_r is not None else str(scope.get("owner_session") or "")
                if esc_tgt:
                    notify_owner_or_wake(
                        conn,
                        str(scope.get("root_swarm_id") or scope_id),
                        scope_id,
                        esc_tgt,
                        str(tr.get("reason") or f"Cyclic edge loop limit reached on step #{step_id}"),
                        ctx=ctx,
                        audience="coordinator" if coord_r is not None else "primary",
                        step_id=int(step_id),
                    )
                    return {"ok": True, "action": "cyclic_edge_escalated", "scope_id": scope_id, "step_id": int(step_id)}

    # 1a. Crashed non-coordinator worker (writer or non-writer) -> retry in-place or 2-Fail Freeze
    if not is_coordinator_role(role) and not step_prof.can_judge and status == "failed":
        crash_reason = "refinery_crashed" if step_prof.name == "refinery" else "worker_crashed"
        return _retry_or_freeze_coder(
            ctx,
            conn,
            scope,
            int(step_id),
            crash_reason,
            failure_delta=f"Previous {role} crashed or exited with failure without submitting ({crash_reason}).",
            attempt_hint=attempt,
        )

    # 1b. Opt-in requires_verdict=1 writer -> reuse persistent @verifier or spawn once
    if (
        eff_step.can_write
        and not is_coordinator_role(role)
        and not step_prof.can_judge
        and step_prof.name != "refinery"
        and int(step.get("requires_verdict") or 0) == 1
        and status in ("done", "waiting")
        and tier in ("B", "C")
        and _has_delta_for(conn, scope_id, step_id, attempt)
        and not _has_open_escalation(step)
    ):
        if not _has_verifier_for(conn, scope_id, step_id, attempt):
            coder_sid = str(step.get("child_session") or "")
            existing_v = _find_reusable_judge_member(
                conn,
                scope_id,
                exclude_sessions=(coder_sid, str(scope.get("owner_session") or "")),
            )
            rv_bundle = _precompute_verifier_bundle(ctx, conn, scope, scope_id, step, [step])
            rv_extra: dict[str, Any] = {
                "verify_of_step": int(step_id),
                "target_step_id": int(step_id),
                "verify_of_attempt": int(attempt),
                "coder_session": coder_sid,
            }
            if rv_bundle and isinstance(rv_bundle.get("fields"), dict) and rv_bundle["fields"]:
                rv_extra["precomputed_verify_bundle"] = rv_bundle["fields"]
            v_step_id = _create_step(
                conn,
                scope_id,
                name=str(existing_v["role_name"]) if existing_v and existing_v.get("role_name") else f"verify-{step.get('lane_key') or step_id}",
                role_profile="verifier",
                objective=(
                    f"Independently verify step {step_id} ({step.get('lane_key') or step.get('name')}) "
                    f"attempt {attempt}. Run acceptance checks and submit PASS or FAIL verdict."
                ),
                acceptance_cmd=str(step.get("evidence_cmd") or packet.get("acceptance_cmd") or ""),
                lane_key=str(existing_v["role_name"]) if existing_v and existing_v.get("role_name") else f"verify-{step_id}-a{attempt}",
                extra_packet=rv_extra,
            )
            spawn_res = spawn_step(ctx, conn, scope_id, v_step_id)
            return {
                "ok": True,
                "action": "spawned_verifier",
                "scope_id": scope_id,
                "verified_step_id": int(step_id),
                "verifier_step_id": v_step_id,
                "spawn": spawn_res,
            }

    # 1c. TOPO-08 / FRIC-10 — the P3 three-turn pocket. A builder that finishes without a
    #     verifier on its own tree gets one automatically (turn 2); that verifier's PASS closes
    #     the scope (turn 3, below). No coordinator turn sits between them.
    if (
        _is_p3_pocket(scope)
        and not _scope_is_primary_direct(scope)
        and eff_step.can_write
        and not is_coordinator_role(role)
        and not step_prof.can_judge
        and step_prof.name != "refinery"
        and status == "done"
        and not packet.get("verify_of_step")
        and not packet.get("p3_autochain")
        and _has_delta_for(conn, scope_id, step_id, attempt)
        and not _has_open_escalation(step)
        and not _has_verifier_for(conn, scope_id, step_id, attempt)
    ):
        p3_res = _p3_autochain_verifier(ctx, conn, scope, step, packet, step_id=int(step_id), attempt=int(attempt))
        if p3_res is not None:
            return p3_res

    # 2. Verifier/auditor completed or crashed -> handle crash replacement, PASS, or FAIL (retry / 2-Fail Freeze)
    if step_prof.can_judge:
        target_step_id = int(packet.get("verify_of_step") or packet.get("target_step_id") or 0)
        target_attempt = int(packet.get("verify_of_attempt") or 1)
        if not target_step_id and status != "failed":
            cs_judge = str(step.get("child_session") or "").strip()
            if cs_judge:
                v_row = conn.execute(
                    "SELECT step_id, attempt FROM artifacts WHERE scope_id = ? AND type = 'verdict' "
                    "AND producer_session = ? AND step_id > 0 AND step_id != ? ORDER BY id DESC LIMIT 1",
                    (scope_id, cs_judge, int(step_id)),
                ).fetchone()
                if v_row is not None:
                    target_step_id = int(v_row["step_id"] or 0)
                    target_attempt = max(1, int(v_row["attempt"] or 1))
        if status == "failed":
            if target_step_id:
                _mark_step_terminal(conn, scope_id, int(step_id), "skipped")
                target_step = _step_fetch(conn, scope_id, target_step_id)
                if not target_step or str(target_step.get("status") or "").lower() in ("skipped", "cancelled", "canceled"):
                    return {
                        "ok": True,
                        "action": "noop_missing_target_step",
                        "scope_id": scope_id,
                        "verified_step_id": target_step_id,
                    }
                v_cur_pkt = _json_loads((step or {}).get("work_packet_json"), {})
                v_fail_txt = str(
                    v_cur_pkt.get("blocker")
                    or v_cur_pkt.get("blocked_reason")
                    or v_cur_pkt.get("last_failure")
                    or v_cur_pkt.get("summary")
                    or ""
                ).lower()
                _det_blocker = any(
                    tok in v_fail_txt
                    for tok in ("probe budget", "read-only", "outside assigned", "no such file", "permission denied", "project_root")
                )
                if _det_blocker:
                    # VER8-01 / LOOP-01: deterministic infra/policy blockers must NOT clone doomed
                    # verify-*-a*-r2 steps or blame the builder — escalate straight to coordinator/Primary.
                    esc_msg = (
                        f"Verifier step #{step_id} hit a deterministic blocker on target step #{target_step_id} "
                        f"(attempt {target_attempt}): {v_fail_txt[:300]}. Not cloning a replacement verifier."
                    )
                    target_owner = str(scope.get("owner_session") or "")
                    notify_owner_or_wake(
                        conn,
                        str(scope.get("root_swarm_id") or scope_id),
                        scope_id,
                        target_owner,
                        esc_msg,
                        ctx=ctx,
                        audience="primary" if not scope.get("parent_scope_id") else "coordinator",
                        by_session=f"step:{step_id}",
                    )
                    return {
                        "ok": True,
                        "action": "escalated_deterministic_verifier_blocker",
                        "scope_id": scope_id,
                        "verified_step_id": target_step_id,
                        "verifier_step_id": int(step_id),
                        "reason": v_fail_txt[:300],
                    }
                max_v_attempts = max(1, int(target_step.get("max_attempts") or 2))
                crashed_count = _crashed_verifier_count(conn, scope_id, target_step_id, target_attempt)
                if crashed_count < max_v_attempts:
                    t_pkt = _json_loads((target_step or {}).get("work_packet_json"), {})
                    cr_bundle = (
                        _precompute_verifier_bundle(ctx, conn, scope, scope_id, target_step, [target_step])
                        if target_step
                        else {}
                    )
                    cr_extra: dict[str, Any] = {
                        "verify_of_step": target_step_id,
                        "target_step_id": target_step_id,
                        "verify_of_attempt": target_attempt,
                        "coder_session": (target_step or {}).get("child_session") or "",
                    }
                    if cr_bundle and isinstance(cr_bundle.get("fields"), dict) and cr_bundle["fields"]:
                        cr_extra["precomputed_verify_bundle"] = cr_bundle["fields"]
                    v_step_id = _create_step(
                        conn,
                        scope_id,
                        name=f"verify-{(target_step or {}).get('lane_key') or target_step_id}",
                        role_profile="verifier",
                        objective=(
                            f"Independently verify step {target_step_id} ({(target_step or {}).get('lane_key') or target_step_id}) "
                            f"attempt {target_attempt} (replacement after verifier crash). Run acceptance checks and submit PASS or FAIL."
                        ),
                        acceptance_cmd=str((target_step or {}).get("evidence_cmd") or t_pkt.get("acceptance_cmd") or ""),
                        lane_key=f"verify-{target_step_id}-a{target_attempt}-r{crashed_count + 1}",
                        extra_packet=cr_extra,
                    )
                    spawn_res = spawn_step(ctx, conn, scope_id, v_step_id)
                    return {
                        "ok": True,
                        "action": "replaced_crashed_verifier",
                        "scope_id": scope_id,
                        "verified_step_id": target_step_id,
                        "verifier_step_id": v_step_id,
                        "spawn": spawn_res,
                    }
                return _retry_or_freeze_coder(
                    ctx,
                    conn,
                    scope,
                    target_step_id,
                    "verifier_crashed",
                    failure_delta="Verification crashed repeatedly (verifier_crashed); re-verify/re-submit.",
                    attempt_hint=target_attempt,
                )
            return _retry_or_freeze_coder(
                ctx,
                conn,
                scope,
                int(step_id),
                f"{role}_crashed",
                failure_delta=f"Previous {role} crashed or exited with failure without submitting ({role}_crashed).",
                attempt_hint=attempt,
            )
        elif target_step_id:
            verdict_art = _latest_verdict_for(conn, scope_id, target_step_id, target_attempt)
            verdict_val = ""
            reason = ""
            if verdict_art:
                meta = _json_loads(verdict_art.get("meta_json"), {})
                raw_v = str(meta.get("verdict") or "").strip().upper()
                verdict_val = raw_v
                reason = str(verdict_art.get("body") or "")
            if verdict_val == "FAIL":
                # Wave 29.3: a Primary-direct graph whose verifier fails the same step twice is
                # structurally under-planned — promote by spawning @coordinator with blocker state.
                if _scope_is_primary_direct(scope) and _verifier_fail_count(conn, scope_id, target_step_id) >= 2:
                    promo_fail = promote_primary_led_scope(
                        ctx,
                        conn,
                        scope,
                        trigger="verifier_failed_twice",
                        reason=reason or "verifier failed the same step twice",
                        blocker_text=reason,
                        step_id=int(target_step_id),
                    )
                    if promo_fail is not None:
                        return promo_fail
                retry_payload = _verdict_retry_payload(verdict_art, reason)
                res = _retry_or_freeze_coder(
                    ctx,
                    conn,
                    scope,
                    target_step_id,
                    reason or "verifier failed",
                    failure_delta=retry_payload["retry_brief"] or "Previous verifier attempt failed.",
                    attempt_hint=target_attempt,
                    retry_brief=retry_payload,
                )
                if isinstance(res, dict):
                    res.setdefault("baton_engine", True)
                    res.setdefault("owned_by_step_id", int(target_step_id))
                return res
            if verdict_val == "PASS" and status == "done":
                if _is_p3_pocket(scope) and not _scope_is_primary_direct(scope):
                    # Turn 3 of the pocket: an independent PASS on the builder's own tree is the
                    # whole close condition, so finalize without waking the coordinator.
                    p3_closed = _p3_finalize_verified_close(
                        ctx, conn, scope, verified_step_id=target_step_id, verdict_text=reason
                    )
                    if p3_closed is not None:
                        return p3_closed
                else:
                    baton_closed = _baton_verified_close(
                        ctx,
                        conn,
                        scope,
                        verified_step_id=target_step_id,
                        verdict_text=reason,
                        verdict_art=verdict_art,
                        verifier_step_id=int(step_id),
                    )
                    if baton_closed is not None:
                        return baton_closed

    # 2a-race. Read-only race_group winner cancels sibling racers cleanly
    rg_name = str(step.get("race_group") or packet.get("race_group") or "").strip()
    if rg_name and not eff_step.can_write and status in ("done", "skipped"):
        sib_fn = getattr(_bus, "step_siblings_in_race_group", None)
        if callable(sib_fn):
            try:
                siblings = sib_fn(conn, scope_id, rg_name, exclude_step_id=int(step_id))
            except Exception:
                siblings = []
            winner_name = str(step.get("lane_key") or step.get("name") or f"step-{step_id}")
            for sib in siblings:
                st_s = str(sib.get("status") or "").lower()
                if st_s in ("done", "skipped", "failed", "blocked"):
                    continue
                sib_cs = str(sib.get("child_session") or "").strip()
                sib_id = int(sib.get("step_id") or 0)
                if sib_cs:
                    with contextlib.suppress(Exception):
                        wake_member(
                            ctx,
                            conn,
                            scope_id,
                            sib_cs,
                            "cancel",
                            message=f"@{winner_name} finished first for race group '{rg_name}'.",
                            by_session=str(step.get("child_session") or ""),
                        )
                if sib_id:
                    _mark_step_terminal(conn, scope_id, sib_id, "skipped")

    # 2b. Zero-token baton downstream dispatch: unblock any queued step whose dependencies are
    # satisfied (including on_fail) and spawn/wake it immediately in Python. Cascade terminal
    # failed/cancelled upstream dependencies so impossible pending steps never strand. An LLM
    # coordinator is only notified if Python dispatch itself fails (exception-only wake).
    if status in ("done", "skipped", "failed", "blocked", "cancelled") and scope.get("state") == "open" and not scope.get("closed_ts"):
        baton_start = _baton_now_ms()
        pending_steps = conn.execute(
            "SELECT * FROM steps WHERE scope_id = ? AND ("
            "(status = 'pending' AND (child_session IS NULL OR child_session = '')) OR status = 'waiting'"
            ") ORDER BY step_id ASC",
            (scope_id,),
        ).fetchall()
        if pending_steps:
            all_st_rows = conn.execute(
                "SELECT step_id, status, work_packet_json FROM steps WHERE scope_id = ?",
                (scope_id,),
            ).fetchall()
            st_by_id: dict[int, str] = {}
            for r in all_st_rows:
                raw_st = str(r["status"] or "").lower()
                if raw_st == "skipped":
                    wp_r = _json_loads(r["work_packet_json"], {})
                    if isinstance(wp_r, dict) and wp_r.get("cancelled"):
                        raw_st = "cancelled"
                elif raw_st == "canceled":
                    raw_st = "cancelled"
                st_by_id[int(r["step_id"])] = raw_st
            optimistic_nonfailed = {
                k: (v if v in ("failed", "cancelled") else "done")
                for k, v in st_by_id.items()
            }
            failed_ids = {k for k, v in st_by_id.items() if v in ("failed", "cancelled")}
            ready_names: list[str] = []
            dispatched: list[dict[str, Any]] = []
            for ps_row in pending_steps:
                ps = dict(ps_row)
                ps_id = int(ps["step_id"])
                if ps_id == int(step_id):
                    continue
                ps_deps = _load_depends_on_expr(ps.get("depends_on_json"))
                dep_ids = _dep_step_ids(ps_deps)
                ps_pkt = _json_loads(ps.get("work_packet_json"), {})
                if str(ps.get("status") or "").lower() == "waiting" and _has_open_escalation(ps):
                    continue
                if str(ps.get("status") or "").lower() == "waiting" and not str(ps.get("child_session") or "").strip():
                    continue
                # Auto-skip unreachable on_fail recovery branches (FSM-15).
                if (
                    isinstance(ps_deps, dict)
                    and set(ps_deps.keys()) == {"on_fail"}
                    and dep_ids
                    and all(st_by_id.get(d) in ("done", "skipped", "cancelled") for d in dep_ids)
                    and not _deps_satisfied_compat(ps, st_by_id)
                ):
                    _update_step_packet(conn, scope_id, ps_id, {"reason": "on_fail_unreachable"})
                    _mark_step_terminal(conn, scope_id, ps_id, "skipped")
                    continue
                if failed_ids and (set(dep_ids) & failed_ids) and not _deps_satisfied_compat(ps, optimistic_nonfailed):
                    _update_step_packet(conn, scope_id, ps_id, {"upstream_failed": int(step_id)})
                    _mark_step_terminal(conn, scope_id, ps_id, "skipped")
                    continue
                if dep_ids and not _deps_satisfied_compat(ps, st_by_id):
                    continue
                if ctx is not None:
                    sp_res: Any = None
                    # Wave 30.1B/C: a planned verifier step dispatched here gets the deterministic
                    # pre-computed bundle + verify_of target before spawn (fail-safe seam).
                    sb_prep = _sync_baton_module()
                    prep_fn = getattr(sb_prep, "_prepare_planned_verifier_bundle", None) if sb_prep is not None else None
                    if callable(prep_fn):
                        with contextlib.suppress(Exception):
                            prep_fn(ctx, conn, scope, scope_id, ps, _steps_in_scope(conn, scope_id))
                    ps_fresh = _step_fetch(conn, scope_id, ps_id) or ps
                    ps_fresh_pkt = _json_loads(ps_fresh.get("work_packet_json"), {})
                    ps_role = str(ps_fresh.get("role_profile") or "")
                    if resolve_role_profile(ps_role).can_judge and not ps_fresh_pkt.get("precomputed_verify_bundle"):
                        all_cur = _steps_in_scope(conn, scope_id)
                        b_list = _baton_builders(all_cur)
                        _ps_deps = {
                            int(d)
                            for d in (_json_loads(ps_fresh.get("depends_on_json"), []) or [])
                            if str(d).strip().isdigit()
                        }
                        dep_builders = [b for b in b_list if int(b.get("step_id") or 0) in _ps_deps]
                        tgt_b = dep_builders[0] if dep_builders else (b_list[0] if b_list else step)
                        ds_bundle = _precompute_verifier_bundle(
                            ctx, conn, scope, scope_id, tgt_b, dep_builders or b_list or [step]
                        )
                        if ds_bundle and isinstance(ds_bundle.get("fields"), dict) and ds_bundle["fields"]:
                            patch_p: dict[str, Any] = {"precomputed_verify_bundle": ds_bundle["fields"]}
                            if not ps_fresh_pkt.get("verify_of_step"):
                                patch_p["verify_of_step"] = int(tgt_b.get("step_id") or step_id)
                                patch_p["target_step_id"] = int(tgt_b.get("step_id") or step_id)
                            _update_step_packet(conn, scope_id, ps_id, patch_p)
                    sp_res = _spawn_step_with_auto_retire(
                        ctx,
                        conn,
                        scope_id,
                        ps_id,
                    )
                    if isinstance(sp_res, dict) and sp_res.get("ok") is not False:
                        dispatched.append({"step_id": ps_id, "spawn": sp_res})
                        continue
                    _sp_err = str((sp_res or {}).get("error") or "").strip() if isinstance(sp_res, dict) else ""
                else:
                    _sp_err = ""
                ps_name = str(ps.get("lane_key") or ps.get("name") or ps_id)
                ready_names.append(f"@{ps_name} ({_sp_err[:120]})" if _sp_err else f"@{ps_name}")
            if dispatched:
                with contextlib.suppress(Exception):
                    _auto_retire_settled_waiting_seats(
                        conn,
                        scope_id,
                        target_state="dormant",
                        preserve_warm_judges=True,
                    )
                signal_board_event()
                return _with_topology_result(
                    {
                        "ok": True,
                        "action": "baton_dispatched_downstream",
                        "scope_id": scope_id,
                        "from_step_id": int(step_id),
                        "dispatched_step_ids": [d["step_id"] for d in dispatched],
                        "dispatches": dispatched,
                        "baton_engine": True,
                        "baton_ms": _baton_ms_since(baton_start),
                    },
                    topo_state,
                )
            if ready_names:
                coord_r = conn.execute(
                    "SELECT role_name, child_session FROM roster "
                    "WHERE scope_id = ? AND LOWER(role_profile) IN ('coordinator', 'lead') AND state != 'retired' "
                    "ORDER BY (state IN ('active','standby','waiting')) DESC, started_ts DESC LIMIT 1",
                    (scope_id,),
                ).fetchone()
                wake_target = str(coord_r["child_session"]) if coord_r is not None else str(scope.get("owner_session") or "")
                wake_label = str(coord_r["role_name"] or "coordinator") if coord_r is not None else ("coordinator" if scope.get("parent_scope_id") else "primary")
                if wake_target and wake_target != str(step.get("child_session") or ""):
                    notify_owner_or_wake(
                        conn,
                        str(scope.get("root_swarm_id") or scope_id),
                        scope_id,
                        wake_target,
                        f"@{wake_label} Prerequisites completed; {', '.join(ready_names)} is now ready to start.",
                        ctx=ctx,
                        audience="coordinator" if (coord_r is not None or scope.get("parent_scope_id")) else "primary",
                        by_session=str(step.get("child_session") or ""),
                    )

        with contextlib.suppress(Exception):
            _auto_retire_settled_waiting_seats(
                conn,
                scope_id,
                target_state="dormant",
                preserve_warm_judges=True,
            )

    # 2c. Closed-loop conflict resolution: seed an @refinery with both lane diffs and their step
    # goals and chain an independent @verifier on swarm/<scope>/integrate. A verified resolution
    # lands the queue; only refinery *and* verification failing leaves the lanes parked for a human.
    chain_fn = getattr(_bus, "reconcile_conflict_chain", None)
    if callable(chain_fn):
        strict = str(_read_config_value(ctx, "qa_gate_mode", "strict") or "strict").strip().lower() != "advisory"
        chain: dict = {}
        with contextlib.suppress(Exception):
            chain = chain_fn(conn, scope_id, strict=strict, actor_session=str(scope.get("owner_session") or ""))
        ref_id = int(chain.get("refinery_step_id") or 0) if chain.get("created") else 0
        if ref_id:
            if _scope_is_primary_direct(scope):
                conflict_txt = (
                    "cross-slice merge/contract conflict: "
                    + ", ".join(str(f) for f in (chain.get("conflict_files") or [])[:8])
                )
                promo_conf = promote_primary_led_scope(
                    ctx,
                    conn,
                    scope,
                    trigger="cross_slice_merge_conflict",
                    reason=conflict_txt,
                    blocker_text=conflict_txt,
                    step_id=int(step_id),
                )
                if promo_conf is not None:
                    return promo_conf
            return {"ok": True, "action": "spawned_conflict_refinery", "scope_id": scope_id,
                    "from_step_id": int(step_id), "refinery_step_id": ref_id,
                    "verifier_step_id": int(chain.get("verifier_step_id") or 0),
                    "conflict_files": list(chain.get("conflict_files") or []),
                    "spawn": spawn_step(ctx, conn, scope_id, ref_id)}

    # 2d. Zero-token baton builder->verifier transition: when every builder lane is done,
    # run the optional chore sweep (when enabled) and dispatch the independent verifier in Python.
    if (
        status == "done"
        and not step_prof.can_judge
        and scope.get("state") == "open"
        and not scope.get("closed_ts")
        and str(scope.get("tier") or "B").upper() in ("B", "C")
        and not _baton_has_live_coordinator(conn, scope_id)
    ):
        baton_start = _baton_now_ms()
        cur_steps = _steps_in_scope(conn, scope_id)
        builders = _baton_builders(cur_steps)
        if builders and _baton_builders_all_done(builders) and not _scope_needs_refinery(conn, scope_id):
            ver_res = _baton_dispatch_verifier(ctx, conn, scope, scope_id, cur_steps, builders)
            if ver_res is not None:
                ver_res["baton_ms"] = _baton_ms_since(baton_start)
                signal_board_event()
                return _with_topology_result(ver_res, topo_state)

    # 3. Check if all steps in scope are terminal (done/skipped) using atomic CAS helpers
    steps = _steps_in_scope(conn, scope_id)
    open_steps = [s for s in steps if str(s.get("status") or "").lower() not in ("done", "skipped", "cancelled", "canceled")]
    if open_steps and steps and scope.get("state") == "open" and not scope.get("closed_ts"):
        worker_steps = [
            s for s in steps if not is_coordinator_role(s.get("role_profile"))
        ]
        st_lookup = {int(s["step_id"]): str(s.get("status") or "").lower() for s in steps}
        optimistic_lookup = {
            k: ("done" if v in ("pending", "active", "waiting") else v)
            for k, v in st_lookup.items()
        }
        no_live_workers = not any(
            str(s.get("status") or "").lower() in ("active", "waiting")
            for s in worker_steps
        )
        all_pending_blocked = all(
            not _deps_satisfied_compat(s, st_lookup)
            and not _deps_satisfied_compat(s, optimistic_lookup)
            for s in worker_steps
            if str(s.get("status") or "").lower() == "pending" and not s.get("child_session")
        )
        if worker_steps and no_live_workers and (
            all(str(s.get("status") or "").lower() in ("done", "skipped", "failed", "blocked", "cancelled", "canceled") for s in worker_steps)
            or (all_pending_blocked and any(str(s.get("status") or "").lower() in ("failed", "blocked") for s in worker_steps))
        ):
            blockers: list[str] = []
            gate_fn = getattr(_bus, "gate_eval", None)
            for ws_item in worker_steps:
                ws_pkt = _json_loads(ws_item.get("work_packet_json"), {})
                if ws_pkt.get("superseded_by"):
                    continue
                ws_st = str(ws_item.get("status") or "").lower()
                ws_lbl = str(ws_item.get("lane_key") or ws_item.get("name") or ws_item.get("step_id"))
                if ws_st in ("failed", "blocked"):
                    blockers.append(f"{ws_lbl} ({ws_st})")
                elif ws_st == "done" and callable(gate_fn):
                    try:
                        gev = gate_fn(conn, scope_id, int(ws_item["step_id"])) or {}
                        if not gev.get("ok"):
                            blockers.append(f"{ws_lbl} (unverified)")
                    except Exception as _ge_exc:
                        logger.warning("gate_eval failed for %s step %s: %s", scope_id, ws_item.get("step_id"), _ge_exc)
                        blockers.append(f"{ws_lbl} (gate_eval_error)")
            coord_row = conn.execute(
                "SELECT role_name, child_session, state FROM roster "
                "WHERE scope_id = ? AND LOWER(role_profile) IN ('coordinator', 'lead') AND state != 'retired' "
                "ORDER BY (state IN ('active','standby','waiting')) DESC, started_ts DESC LIMIT 1",
                (scope_id,),
            ).fetchone()
            _coord_st = str(coord_row["state"] or "").lower() if coord_row is not None else ""
            if coord_row is not None and _coord_st in ("waiting", "standby", "idle", "sleeping"):
                coord_cs = str(coord_row["child_session"] or "")
                if coord_cs and coord_cs != str(step.get("child_session") or ""):
                    cname = str(coord_row["role_name"] or "coordinator")
                    msg_c = (
                        f"@{cname} Teammates paused cleanly, but these tasks block closing: {', '.join(blockers[:8])}. "
                        "Retry/verify them, supersede them, or force shutdown via hive_scope(action='close', force=True) / hive_scope(action='cancel')."
                        if blockers
                        else f"@{cname} All teammate tasks have finished. Review or verify the results, retire finished teammates, and submit your final summary to @primary."
                    )
                    notify_owner_or_wake(
                        conn,
                        str(scope.get("root_swarm_id") or scope_id),
                        scope_id,
                        coord_cs,
                        msg_c,
                        ctx=ctx,
                        audience="coordinator",
                        by_session=str(step.get("child_session") or ""),
                    )
            elif coord_row is None or _coord_st in ("error", "dormant", "paused", "blocked", "stopped"):
                # SD-03: if coordinator is absent, errored, or dormant, escalate directly to owner/Primary.
                owner_cs = str(scope.get("owner_session") or "")
                if owner_cs and owner_cs != str(step.get("child_session") or ""):
                    is_root = not scope.get("parent_scope_id")
                    olabel = "primary" if is_root else "coordinator"
                    msg_o = (
                        f"@{olabel} Teammates are idle, but these tasks still block clean close: {', '.join(blockers[:8])}. "
                        "Retry them with hive_spawn, close anyway with hive_scope(action='close', force=True, summary=...), or stop via hive_scope(action='cancel')."
                        if blockers
                        else f"@{olabel} All teammate tasks have finished. Review the deliverables and close the swarm when ready."
                    )
                    notify_owner_or_wake(
                        conn,
                        str(scope.get("root_swarm_id") or scope_id),
                        scope_id,
                        owner_cs,
                        msg_o,
                        ctx=ctx,
                        audience=olabel,
                        by_session=str(step.get("child_session") or ""),
                    )
    if not open_steps and steps and str(scope.get("state") or "").strip().lower() == "open" and not scope.get("closed_ts"):
        if tier in ("B", "C") and _scope_needs_refinery(conn, scope_id):
            claim_ref_fn = getattr(_bus, "scope_claim_refinery", None)
            if callable(claim_ref_fn):
                coder_cmds = [
                    str(s.get("evidence_cmd") or "").strip()
                    for s in steps
                    if resolve_role_profile(str(s.get("role_profile") or "")).needs_refinery
                    and str(s.get("evidence_cmd") or "").strip()
                ]
                _cmd_sep = "; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; " if os.name == "nt" else " && "
                ref_cmd = _cmd_sep.join(dict.fromkeys(coder_cmds)) if coder_cmds else ""
                ref_kwargs: dict[str, Any] = {
                    "work_packet": {
                        "objective": f"Integrate verified changes for scope {scope_id} and run final suite.",
                        "acceptance_cmd": ref_cmd,
                        "lane_key": "refinery",
                    },
                }
                sig = inspect.signature(claim_ref_fn)
                if "require_multi_mutator" in sig.parameters:
                    ref_kwargs["require_multi_mutator"] = True
                ref_id = claim_ref_fn(conn, scope_id, **ref_kwargs)
                if ref_id and ref_cmd:
                    _db_write(
                        conn,
                        lambda: conn.execute(
                            "UPDATE steps SET evidence_cmd = ? WHERE scope_id = ? AND step_id = ?",
                            (ref_cmd, scope_id, int(ref_id)),
                        ),
                    )
            else:
                ref_id = None
            if ref_id:
                spawn_res = spawn_step(ctx, conn, scope_id, int(ref_id))
                return {
                    "ok": True,
                    "action": "spawned_refinery",
                    "scope_id": scope_id,
                    "refinery_step_id": int(ref_id),
                    "spawn": spawn_res,
                }

        # SILENT-04: the round converged. An active campaign for this scope rolls over into its
        # next epoch here (or stops with a stored morning digest when a cap/breaker says so),
        # before the digest is claimed, so a duplicate hook call cannot drop the round.
        campaign_res: dict | None = None
        with contextlib.suppress(Exception):
            campaign_res = _campaign_round_complete(ctx, conn, scope, steps)

        claim_dig_fn = getattr(_bus, "scope_claim_digest", None)
        claimed_digest = bool(claim_dig_fn(conn, scope_id)) if callable(claim_dig_fn) else True
        if not claimed_digest:
            return {
                "ok": True,
                "action": "noop",
                "reason": "digest_or_refinery_already_claimed",
                "scope_id": scope_id,
                **({"campaign": campaign_res} if campaign_res else {}),
            }

        # Wave 28.8 post-wave @chore pit crew: route solely through _baton_run_chore
        # so chore_sweep=False and auto_format=False opt-outs and idempotency are honored.
        chore_summary: dict | None = None
        try:
            chore_summary = _baton_run_chore(ctx, conn, scope, scope_id, steps)
        except Exception as exc:
            logger.warning("post-wave _baton_run_chore failed for scope=%s: %s", scope_id, exc)

        digest = _compile_scope_digest(conn, scope, steps)
        target_scope = scope.get("parent_scope_id") or scope_id
        now_dig = time.time()
        dig_producer = scope.get("owner_session") or scope_id
        dig_name = f"scope_digest:{scope_id}"

        def _upsert_digest_artifact() -> None:
            # Preserve any wave fingerprint stored in artifacts.meta_json by bus.scope_claim_digest.
            cur = conn.execute(
                """
                UPDATE artifacts
                   SET body = ?, producer_session = ?, created_ts = ?
                 WHERE scope_id = ? AND step_id = 0 AND attempt = 1 AND name = ? AND type = 'scope_digest'
                """,
                (digest, dig_producer, now_dig, target_scope, dig_name),
            )
            if not cur.rowcount:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO artifacts
                        (scope_id, step_id, attempt, name, type, body, meta_json, git_tree_sha, producer_session, created_ts)
                    VALUES (?, 0, 1, ?, 'scope_digest', ?, '{}', '', ?, ?)
                    """,
                    (target_scope, dig_name, digest, dig_producer, now_dig),
                )

        with contextlib.suppress(Exception):
            _db_write(conn, _upsert_digest_artifact)
        notify_owner_or_wake(
            conn,
            str(scope.get("root_swarm_id") or scope_id),
            str(target_scope),
            str(scope.get("owner_session") or ""),
            f"[System note: swarm scope={scope_id} kind=scope_ready]\nTeam update: {digest}",
            ctx=ctx,
            audience="primary" if not scope.get("parent_scope_id") else "coordinator",
        )
        return _with_topology_result({
            "ok": True,
            "action": "scope_digest_ready",
            "scope_id": scope_id,
            "digest": digest,
            **({"campaign": campaign_res} if campaign_res else {}),
            **({"chore": chore_summary} if chore_summary else {}),
        }, topo_state)

    ready = _bus.step_ready(conn, scope_id) if hasattr(_bus, "step_ready") else []
    signal_board_event()
    return _with_topology_result({
        "ok": True,
        "action": "step_completed",
        "scope_id": scope_id,
        "step_id": int(step_id),
        "ready_step_ids": [int(s["step_id"]) for s in ready if isinstance(s, dict) and "step_id" in s],
    }, topo_state)


def on_step_completed(ctx: Any, conn: Any, scope_id: str, step_id: int) -> dict:
    """Wave 30.1A wrapper: run the outer loop, then wake any synchronous wait=True waiter."""
    sid = str(scope_id or "")
    sb = _sync_baton_module()
    begin = getattr(sb, "begin_outer_step", None) if sb is not None else None
    end = getattr(sb, "end_outer_step", None) if sb is not None else None
    if callable(begin):
        try:
            begin(sid)
        except Exception as exc:
            logger.warning("begin_outer_step failed for scope=%s: %s", sid, exc)
    try:
        return _on_step_completed_impl(ctx, conn, scope_id, step_id)
    finally:
        if callable(end):
            try:
                end(sid)
            except Exception as exc:
                logger.warning("end_outer_step failed for scope=%s: %s", sid, exc)
        _notify_sync_wait(sid, reason="step_completed")
