"""Universal ``.swarm/workflows/*.yaml`` workflow engine (Wave 28.10).

This module deliberately does **not** create a second workflow loader: it layers the Wave
28.10 composition primitives on top of the v27 TOPO-10 loader/normalizer in
``_bus/steps_dag.py`` (``load_workflow``, ``workflow_catalog``, ``workflow_subtasks``,
``workflow_first_turn``, ``_normalize_workflow``). The bus normalizer expands ``map_shards``,
``race_group``, ``fork_universes``, ``breakpoints``, ``blind_round`` and
``verification_posture`` into ordinary workflow steps; this module validates casting
confinement over those steps and compiles the executable plan (topology playbook, blind
rounds, breakpoints, race/fork groups and verification posture) for the runner.
"""
from __future__ import annotations

import sys
from typing import Any

#: Fallback copies of the constants owned by ``_bus/steps_dag.py`` (bus values win).
_DEFAULT_TOPOLOGIES: tuple[str, ...] = (
    "solo",
    "sequential",
    "parallel",
    "router",
    "hierarchical",
    "generator_critic",
    "iterative_refinement",
    "handoff",
    "group_chat",
    "magentic",
    "blackboard",
    "hitl",
)

_DEFAULT_LEGACY: tuple[str, ...] = ("flat", "fan_in", "race")

_DEFAULT_POSTURES: tuple[str, ...] = (
    "flow_off",
    "fact_source_check",
    "dynamic_rubric",
    "executable_oracle",
)

_TOPOLOGY_ALIASES: dict[str, str] = {
    "fanout_gather": "parallel",
    "dispatcher": "router",
    "pyramid": "hierarchical",
    "maker_critic": "generator_critic",
    "generator-critic": "generator_critic",
    "refinement": "iterative_refinement",
    "iterative-refinement": "iterative_refinement",
    "baton": "handoff",
    "baton_pass": "handoff",
    "chat": "group_chat",
    "group-chat": "group_chat",
    "magentic_dual_ledger": "magentic",
    "human_in_the_loop": "hitl",
    "human-in-the-loop": "hitl",
}

#: The shape each topology contributes to the compiled plan. Legacy v27 spellings reuse the
#: closest canonical shape so old workflows keep running.
_TOPOLOGY_PLAYBOOKS: dict[str, dict[str, Any]] = {
    "solo": {
        "phases": ["execute"],
        "fanout": 0,
        "gather": False,
        "description": "Direct single-agent execution with full tools and zero delegation hops.",
    },
    "sequential": {
        "phases": ["stage-1", "stage-2", "stage-3"],
        "fanout": 0,
        "gather": False,
        "description": "Deterministic linear assembly line passing typed artifacts forward.",
    },
    "parallel": {
        "phases": ["fanout", "gather"],
        "fanout": True,
        "gather": True,
        "description": "Concurrent shards or reviewers converging into a gather synthesizer.",
    },
    "router": {
        "phases": ["triage", "handoff"],
        "fanout": False,
        "gather": False,
        "description": "Fast front-door intent triage transferring ownership to the best specialist.",
    },
    "hierarchical": {
        "phases": ["coordinate", "workstreams", "integrate"],
        "fanout": True,
        "gather": True,
        "description": "Multi-tier Primary <-> @coordinator <-> @lead <-> workers tree.",
    },
    "generator_critic": {
        "phases": ["generate", "critique", "iterate"],
        "fanout": False,
        "gather": False,
        "description": "Paired maker and blinded verifier/critic iterate until the oracle passes.",
    },
    "iterative_refinement": {
        "phases": ["baseline", "modify", "benchmark", "keep_or_revert"],
        "fanout": False,
        "gather": False,
        "description": "Stateful metric-optimization loop: modify, benchmark, parse metric, keep or revert.",
    },
    "handoff": {
        "phases": ["handoff"],
        "fanout": False,
        "gather": False,
        "description": "Peer-to-peer control transfer between specialists with no central bottleneck.",
    },
    "group_chat": {
        "phases": ["room", "synthesize"],
        "fanout": True,
        "gather": True,
        "description": "Shared multi-specialist room with round-robin or relevance speaker selection.",
    },
    "magentic": {
        "phases": ["task_ledger", "progress_ledger", "replan"],
        "fanout": False,
        "gather": False,
        "description": "Adaptive manager keeping task and progress ledgers and replanning on pushback.",
    },
    "blackboard": {
        "phases": ["subscribe", "publish", "react"],
        "fanout": True,
        "gather": False,
        "description": "Event-driven stigmergic coordination through subscribed memory facts.",
    },
    "hitl": {
        "phases": ["execute", "breakpoint", "resume"],
        "fanout": False,
        "gather": False,
        "description": "Declarative human pause, approve and steer checkpoints at risk thresholds.",
    },
    # Legacy v27 spellings.
    "flat": {
        "phases": ["stage-1", "stage-2", "stage-3"],
        "fanout": False,
        "gather": False,
        "legacy": True,
        "description": "Legacy flat sequential workflow shape (v27 TOPO-10).",
    },
    "fan_in": {
        "phases": ["fanout", "gather"],
        "fanout": True,
        "gather": True,
        "legacy": True,
        "description": "Legacy v27 fan-in map/reduce shape.",
    },
    "race": {
        "phases": ["fanout", "judge"],
        "fanout": True,
        "gather": False,
        "race": True,
        "legacy": True,
        "description": "Legacy v27 best-of-race shape with a judging step.",
    },
}


def _bus_mod() -> Any:
    for mod in list(sys.modules.values()):
        name = str(getattr(mod, "__name__", "") or "")
        if name.endswith(".bus") or name == "bus":
            if hasattr(mod, "load_workflow") and hasattr(mod, "_normalize_workflow"):
                return mod
    try:
        from .. import bus as _b  # type: ignore[import-not-found]

        return _b
    except Exception:
        pass
    try:
        import bus as _b  # type: ignore[no-redef]

        return _b
    except Exception:
        return None


def _casting_mod() -> Any:
    try:
        from . import casting as _c  # type: ignore[import-not-found]

        return _c
    except Exception:
        pass
    try:
        from _protocols import casting as _c  # type: ignore[no-redef]

        return _c
    except Exception:
        return None


def _topologies() -> tuple[str, ...]:
    bus_m = _bus_mod()
    raw = getattr(bus_m, "WORKFLOW_TOPOLOGIES", None) if bus_m is not None else None
    return tuple(raw) if isinstance(raw, (list, tuple)) and raw else _DEFAULT_TOPOLOGIES


def _legacy_topologies() -> tuple[str, ...]:
    bus_m = _bus_mod()
    raw = getattr(bus_m, "WORKFLOW_LEGACY_TOPOLOGIES", None) if bus_m is not None else None
    return tuple(raw) if isinstance(raw, (list, tuple)) and raw else _DEFAULT_LEGACY


def _postures() -> tuple[str, ...]:
    bus_m = _bus_mod()
    raw = getattr(bus_m, "WORKFLOW_VERIFICATION_POSTURES", None) if bus_m is not None else None
    return tuple(raw) if isinstance(raw, (list, tuple)) and raw else _DEFAULT_POSTURES


def topologies() -> list[str]:
    """The 12 canonical v28 topologies a workflow may compose."""
    return list(_topologies())


def normalize_topology(topology: Any) -> str | None:
    """Canonicalise a topology spelling (``None`` when unknown)."""
    bus_m = _bus_mod()
    fn = getattr(bus_m, "_normalize_topology", None) if bus_m is not None else None
    if callable(fn):
        return fn(topology)
    text = str(topology or "").strip().lower().replace(" ", "_")
    if not text:
        return "sequential"
    text = _TOPOLOGY_ALIASES.get(text, text)
    if text in _topologies() or text in _legacy_topologies():
        return text
    return None


def topology_playbook(topology: Any) -> dict[str, Any] | None:
    """Return the phase playbook for *topology* (all 12 canonical + legacy v27 shapes)."""
    mode = normalize_topology(topology)
    if mode is None:
        return None
    shape = _TOPOLOGY_PLAYBOOKS.get(mode)
    if shape is None:
        return None
    out = {
        "mode": mode,
        "canonical": mode in _topologies(),
        "legacy": bool(shape.get("legacy", False)),
        "phases": list(shape["phases"]),
        "fanout": bool(shape.get("fanout", False)),
        "gather": bool(shape.get("gather", False)),
        "race": bool(shape.get("race", False)),
        "description": str(shape.get("description") or ""),
    }
    return out


def _casting_check(template: dict[str, Any], *, project_root: str = "", goal: str = "") -> dict[str, Any]:
    casting = _casting_mod()
    if casting is None:
        return {"ok": True, "casts": [], "template_cast": [], "errors": [], "unavailable": True}
    return casting.cast_for_workflow(template, project_root=project_root, goal=goal)


def _enrich_template(template: dict[str, Any], *, project_root: str = "", goal: str = "") -> dict[str, Any] | None:
    casting_result = _casting_check(template, project_root=project_root, goal=goal)
    if not casting_result.get("ok", True):
        return None
    out = dict(template)
    out["casting"] = casting_result
    out["topology_playbook"] = topology_playbook(template.get("topology"))
    return out


def load_workflow_result(
    name: str,
    *,
    project_root: str = "",
    bus_root: str = "",
    goal: str = "",
) -> dict[str, Any]:
    """Load through the one v27 TOPO-10 loader and report why a workflow was refused."""
    bus_m = _bus_mod()
    fn = getattr(bus_m, "load_workflow", None) if bus_m is not None else None
    if not callable(fn):
        return {"ok": False, "template": None, "error": "workflow loader unavailable", "error_code": "loader_unavailable"}
    template = fn(name, project_root=project_root, bus_root=bus_root)
    if not isinstance(template, dict):
        return {"ok": False, "template": None, "error": f"unknown or invalid workflow {name!r}", "error_code": "unknown_workflow"}
    casting_result = _casting_check(template, project_root=project_root, goal=goal)
    if not casting_result.get("ok", True):
        return {
            "ok": False,
            "template": None,
            "error": "workflow casting refused: skeleton confinement violation or unknown persona",
            "error_code": "casting_refused",
            "casting": casting_result,
            "source": template.get("source") or "",
        }
    out = dict(template)
    out["casting"] = casting_result
    out["topology_playbook"] = topology_playbook(template.get("topology"))
    return {"ok": True, "template": out, "error": "", "error_code": "", "source": template.get("source") or ""}


def load_workflow(
    name: str,
    *,
    project_root: str = "",
    bus_root: str = "",
    goal: str = "",
) -> dict[str, Any] | None:
    """Enriched workflow template (``None`` when unknown, malformed, or casting-refused)."""
    res = load_workflow_result(name, project_root=project_root, bus_root=bus_root, goal=goal)
    return res.get("template") if res.get("ok") else None


def compose_workflow(
    raw: Any,
    *,
    name: str = "",
    project_root: str = "",
    goal: str = "",
) -> dict[str, Any] | None:
    """Compile an ad-hoc workflow mapping through the *same* v27 normalizer (no duplicate loader)."""
    bus_m = _bus_mod()
    normalize = getattr(bus_m, "_normalize_workflow", None) if bus_m is not None else None
    if not callable(normalize):
        return None
    template = normalize(raw, name=name, source="composed")
    if not isinstance(template, dict):
        return None
    return _enrich_template(template, project_root=project_root, goal=goal)


def workflow_catalog(*, project_root: str = "", bus_root: str = "") -> list[dict[str, Any]]:
    """Every selectable workflow (built-ins + ``.swarm/workflows/*.yaml`` overrides), enriched."""
    bus_m = _bus_mod()
    fn = getattr(bus_m, "workflow_catalog", None) if bus_m is not None else None
    if not callable(fn):
        return []
    rows = fn(project_root=project_root, bus_root=bus_root) or []
    out: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        item = dict(row)
        playbook = topology_playbook(item.get("topology"))
        item["topology_playbook"] = playbook
        out.append(item)
    return out


def workflow_subtasks(template: dict[str, Any], *, goal: str = "", paths: list[str] | None = None) -> list[dict[str, Any]]:
    """Compile the template's DAG subtasks through the v27 compiler and overlay casting."""
    bus_m = _bus_mod()
    fn = getattr(bus_m, "workflow_subtasks", None) if bus_m is not None else None
    if not callable(fn) or not isinstance(template, dict):
        return []
    subtasks = fn(template, goal=goal, paths=paths) or []
    casting_result = _casting_check(template, goal=goal)
    cast_by_step = {
        str(c.get("step") or ""): c
        for c in (casting_result.get("casts") or [])
        if isinstance(c, dict) and c.get("cast")
    }
    out: list[dict[str, Any]] = []
    for sub in subtasks:
        if not isinstance(sub, dict):
            continue
        row = dict(sub)
        cast = cast_by_step.get(str(row.get("name") or ""))
        if cast:
            row["cast"] = {k: cast.get(k) for k in ("persona", "persona_name", "skeleton", "role_profile", "role_clamped", "mascot", "capabilities")}
            # The persona's immutable skeleton owns the effective role: a workflow's wider
            # declared role may never escalate a read-only/judge persona into a writer/manager.
            if cast.get("role_profile") and str(row.get("role") or "") != str(cast.get("role_profile")):
                row["declared_role"] = str(row.get("role") or "")
                row["role"] = str(cast["role_profile"])
                row["role_clamped"] = True
        out.append(row)
    return out


def compile_plan(
    template: dict[str, Any],
    *,
    goal: str = "",
    paths: list[str] | None = None,
    project_root: str = "",
) -> dict[str, Any]:
    """Compile a normalized workflow template into the runner's executable plan."""
    if not isinstance(template, dict):
        return {"ok": False, "error": "workflow template is required", "error_code": "invalid_template"}
    playbook = topology_playbook(template.get("topology"))
    if playbook is None:
        return {"ok": False, "error": f"unknown topology {template.get('topology')!r}", "error_code": "unknown_topology"}
    casting_result = _casting_check(template, project_root=project_root, goal=goal)
    if not casting_result.get("ok", True):
        return {
            "ok": False,
            "error": "casting refused: skeleton confinement violation or unknown persona",
            "error_code": "casting_refused",
            "casting": casting_result,
        }
    subtasks = workflow_subtasks(template, goal=goal, paths=paths)
    step_names = [str(s.get("name") or "") for s in subtasks]
    race_groups: dict[str, list[str]] = {}
    fork_groups: dict[str, list[str]] = {}
    for s in subtasks:
        rg = str(s.get("race_group") or "").strip()
        if rg:
            race_groups.setdefault(rg, []).append(str(s.get("name") or ""))
        fg = str(s.get("fork_group") or "").strip()
        if fg:
            fork_groups.setdefault(fg, []).append(str(s.get("name") or ""))
    blind = bool(template.get("blind_round"))
    rounds: list[dict[str, Any]] = []
    if blind:
        rounds = [
            {
                "round": 1,
                "mode": "commit-before-read",
                "commit_required_before_read": True,
                "steps": list(step_names),
                "note": "Every peer persists a commitment hash + summary before reading sibling conclusions.",
            },
            {
                "round": 2,
                "mode": "cross-examination",
                "requires_falsifier_to_flip": True,
                "protect_minority_dissent": True,
                "steps": list(step_names),
                "note": "A request_changes -> approve flip needs a new verified tool output or concrete falsifier; unrefuted warnings stay in the Protected Minority Dissent Box.",
            },
        ]
    bus_m = _bus_mod()
    first_fn = getattr(bus_m, "workflow_first_turn", None) if bus_m is not None else None
    first_turn = first_fn(template) if callable(first_fn) else {}
    return {
        "ok": True,
        "workflow": str(template.get("name") or ""),
        "title": str(template.get("title") or template.get("name") or ""),
        "source": str(template.get("source") or ""),
        "topology": str(template.get("topology") or ""),
        "topology_playbook": playbook,
        "steps": subtasks,
        "step_names": step_names,
        "first_turn": first_turn or {},
        "blind_round": blind,
        "rounds": rounds,
        "race_groups": race_groups,
        "fork_universes": template.get("fork_universes") or {},
        "fork_groups": fork_groups,
        "map_shards": template.get("map_shards") or {},
        "breakpoints": [dict(b) for b in (template.get("breakpoints") or []) if isinstance(b, dict)],
        "verification_posture": template.get("verification_posture"),
        "casting": casting_result,
        "postures": list(_postures()),
    }
