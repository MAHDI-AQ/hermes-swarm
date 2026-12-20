"""Universal ``.swarm/workflows/*.yaml`` workflow engine.

Layers workflow composition primitives on top of the loader/normalizer in
``_bus/steps_dag.py`` (``load_workflow``, ``workflow_catalog``, ``workflow_subtasks``,
``workflow_first_turn``, ``_normalize_workflow``) and sources the canonical topology
catalog from ``_protocols/topologies.py``.
"""
from __future__ import annotations

import sys
from typing import Any

try:
    from . import topologies as _topo_mod  # type: ignore[import-not-found]
except Exception:
    try:
        from _protocols import topologies as _topo_mod  # type: ignore[no-redef]
    except Exception:
        _topo_mod = None  # type: ignore[assignment]

_DEFAULT_TOPOLOGIES: tuple[str, ...] = tuple(
    getattr(_topo_mod, "CANONICAL_TOPOLOGIES", ())
    or (
        "solo", "sequential", "parallel", "router", "hierarchical", "generator_critic",
        "iterative_refinement", "handoff", "group_chat", "magentic", "blackboard", "hitl",
    )
)

_DEFAULT_LEGACY: tuple[str, ...] = ("flat", "fan_in", "race")

_DEFAULT_POSTURES: tuple[str, ...] = (
    "flow_off",
    "fact_source_check",
    "dynamic_rubric",
    "executable_oracle",
)

_TOPOLOGY_ALIASES: dict[str, str] = dict(getattr(_topo_mod, "ALIASES", {}) or {})
_TOPOLOGY_ALIASES.update(
    {
        "generator-critic": "generator_critic",
        "iterative-refinement": "iterative_refinement",
        "group-chat": "group_chat",
        "magentic_dual_ledger": "magentic",
        "human-in-the-loop": "hitl",
    }
)

_TOPOLOGY_SHAPES: dict[str, dict[str, Any]] = {
    "solo": {"phases": ["execute"], "fanout": False, "gather": False},
    "sequential": {"phases": ["stage-1", "stage-2", "stage-3"], "fanout": False, "gather": False},
    "parallel": {"phases": ["fanout", "gather"], "fanout": True, "gather": True},
    "router": {"phases": ["triage", "handoff"], "fanout": False, "gather": False},
    "hierarchical": {"phases": ["coordinate", "workstreams", "integrate"], "fanout": True, "gather": True},
    "generator_critic": {"phases": ["generate", "critique", "iterate"], "fanout": False, "gather": False},
    "iterative_refinement": {"phases": ["baseline", "modify", "benchmark", "keep_or_revert"], "fanout": False, "gather": False},
    "handoff": {"phases": ["handoff"], "fanout": False, "gather": False},
    "group_chat": {"phases": ["room", "synthesize"], "fanout": True, "gather": True},
    "magentic": {"phases": ["task_ledger", "progress_ledger", "replan"], "fanout": False, "gather": False},
    "blackboard": {"phases": ["subscribe", "publish", "react"], "fanout": True, "gather": False},
    "hitl": {"phases": ["execute", "breakpoint", "resume"], "fanout": False, "gather": False},
    "flat": {"phases": ["stage-1", "stage-2", "stage-3"], "fanout": False, "gather": False, "legacy": True, "description": "Legacy flat sequential workflow shape."},
    "fan_in": {"phases": ["fanout", "gather"], "fanout": True, "gather": True, "legacy": True, "description": "Legacy fan-in map/reduce shape."},
    "race": {"phases": ["fanout", "judge"], "fanout": True, "gather": False, "race": True, "legacy": True, "description": "Legacy best-of-race shape with a judging step."},
}


def _topology_description(mode: str, shape: dict[str, Any]) -> str:
    if shape.get("description"):
        return str(shape["description"])
    specs = getattr(_topo_mod, "TOPOLOGIES", None) if _topo_mod is not None else None
    spec = specs.get(mode) if isinstance(specs, dict) else None
    return str(getattr(spec, "description", "") or "")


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
    """The 12 canonical topologies a workflow may compose."""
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
    if _topo_mod is not None and callable(getattr(_topo_mod, "normalize_topology", None)):
        try:
            return str(_topo_mod.normalize_topology(text, strict=True))
        except Exception:
            return None
    return None


def topology_playbook(topology: Any) -> dict[str, Any] | None:
    """Return the phase playbook for *topology* (all 12 canonical + legacy shapes)."""
    mode = normalize_topology(topology)
    if mode is None:
        return None
    shape = _TOPOLOGY_SHAPES.get(mode)
    if shape is None:
        return None
    return {
        "mode": mode,
        "canonical": mode in _topologies(),
        "legacy": bool(shape.get("legacy", False)),
        "phases": list(shape["phases"]),
        "fanout": bool(shape.get("fanout", False)),
        "gather": bool(shape.get("gather", False)),
        "race": bool(shape.get("race", False)),
        "description": _topology_description(mode, shape),
    }


def _enrich_template(template: dict[str, Any], *, project_root: str = "", goal: str = "") -> dict[str, Any] | None:
    out = dict(template)
    out["topology_playbook"] = topology_playbook(template.get("topology"))
    return out


def load_workflow_result(
    name: str,
    *,
    project_root: str = "",
    bus_root: str = "",
    goal: str = "",
) -> dict[str, Any]:
    """Load through the one TOPO-10 loader and enrich with topology playbook."""
    bus_m = _bus_mod()
    fn = getattr(bus_m, "load_workflow", None) if bus_m is not None else None
    if not callable(fn):
        return {"ok": False, "template": None, "error": "workflow loader unavailable", "error_code": "loader_unavailable"}
    template = fn(name, project_root=project_root, bus_root=bus_root)
    if not isinstance(template, dict):
        return {"ok": False, "template": None, "error": f"unknown or invalid workflow {name!r}", "error_code": "unknown_workflow"}
    out = dict(template)
    out["topology_playbook"] = topology_playbook(template.get("topology"))
    return {"ok": True, "template": out, "error": "", "error_code": "", "source": template.get("source") or ""}


def load_workflow(
    name: str,
    *,
    project_root: str = "",
    bus_root: str = "",
    goal: str = "",
) -> dict[str, Any] | None:
    """Enriched workflow template (``None`` when unknown or malformed)."""
    res = load_workflow_result(name, project_root=project_root, bus_root=bus_root, goal=goal)
    return res.get("template") if res.get("ok") else None


def compose_workflow(
    raw: Any,
    *,
    name: str = "",
    project_root: str = "",
    goal: str = "",
) -> dict[str, Any] | None:
    """Compile an ad-hoc workflow mapping through the same normalizer (no duplicate loader)."""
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
        item["topology_playbook"] = topology_playbook(item.get("topology"))
        out.append(item)
    return out


def workflow_subtasks(template: dict[str, Any], *, goal: str = "", paths: list[str] | None = None) -> list[dict[str, Any]]:
    """Compile the template's DAG subtasks through the bus workflow compiler."""
    bus_m = _bus_mod()
    fn = getattr(bus_m, "workflow_subtasks", None) if bus_m is not None else None
    if not callable(fn) or not isinstance(template, dict):
        return []
    subtasks = fn(template, goal=goal, paths=paths) or []
    return [dict(sub) for sub in subtasks if isinstance(sub, dict)]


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
        "postures": list(_postures()),
    }
