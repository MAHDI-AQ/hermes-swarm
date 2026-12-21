"""Core topology engine for the 12 canonical orchestration topologies (Wave 28.9).

Every topology is expressed as a deterministic, JSON-serialisable *execution plan*
over one unified node/edge/stage model, plus the small domain helpers each pattern
needs to behave correctly:

  1. ``solo``               — direct single-agent execution, zero delegation hops
  2. ``sequential``         — linear assembly line passing typed artifacts forward
  3. ``parallel``           — ``fanout_gather``: concurrent shards into a gather synthesizer
  4. ``router``             — fast front-door triage, 100% ownership transfer
  5. ``hierarchical``       — ``pyramid``: coordinator -> leads -> workers
  6. ``generator_critic``   — maker <-> blinded verifier/critic dyad
  7. ``iterative_refinement`` — numeric metric keep/revert loop
  8. ``handoff``            — decentralized peer-to-peer baton pass, no coordinator
  9. ``group_chat``         — shared room with round-robin or relevance speaker selection
 10. ``magentic``           — adaptive dual-ledger manager (see ``magentic_ledger.py``)
 11. ``blackboard``         — reactive stigmergy via ``subscribe_facts_json`` triggers
 12. ``hitl``               — declarative human pause/approve/steer checkpoints

Also computes the ``CriticalSteps`` speedup telemetry from a plan plus per-node step
counts: ``critical_steps`` (longest weighted path), ``total_steps`` (sum over all
nodes), and ``parallel_speedup_factor = total_steps / critical_steps``.
"""
from __future__ import annotations

import fnmatch
import json
import re
from dataclasses import asdict, dataclass
from typing import Any, Iterable, Mapping, Sequence

DEFAULT_RISK_THRESHOLD = 0.8
_EPS = 1e-9
_MODE_KEYS = ("solo", "sequential", "parallel", "router", "hierarchical", "generator_critic",
              "iterative_refinement", "handoff", "group_chat", "magentic", "blackboard", "hitl")


class UnknownTopologyError(ValueError):
    """Raised when a mode name does not resolve to one of the 12 topologies."""


@dataclass(frozen=True)
class TopologySpec:
    id: str
    title: str
    family: str
    description: str
    aliases: tuple[str, ...]
    coordinator: bool = False
    parallel: bool = False
    requires_human: bool = False
    default_params: tuple[tuple[str, Any], ...] = ()

    def as_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["aliases"] = list(self.aliases)
        data["default_params"] = dict(self.default_params)
        return data


_SPECS: tuple[TopologySpec, ...] = (
    TopologySpec(
        "solo", "Solo", "single",
        "Direct single-agent execution with full tools/skills and zero delegation hops.",
        ("single", "direct", "solo_turbo", "alone", "minimal"),
        default_params=(("delegation_hops", 0), ("tools", "full")),
    ),
    TopologySpec(
        "sequential", "Sequential", "linear",
        "Deterministic linear assembly line passing typed artifacts forward.",
        ("sequence", "linear", "pipeline", "assembly_line"),
        default_params=(("artifact_flow", True),),
    ),
    TopologySpec(
        "parallel", "Parallel / fanout_gather", "fanout",
        "Concurrent execution across independent shards/reviewers converging into a gather synthesizer.",
        ("fanout_gather", "fanout", "fanoutgather", "map_reduce", "shards"),
        parallel=True,
        default_params=(("fanout_width", 3), ("gather", True)),
    ),
    TopologySpec(
        "router", "Router / dispatcher", "dispatch",
        "Fast front-door intent triage transferring 100% turn ownership to the best-matched specialist.",
        ("dispatcher", "dispatch", "triage", "front_door"),
        default_params=(("ownership_transfer", "100%"),),
    ),
    TopologySpec(
        "hierarchical", "Hierarchical / pyramid", "tree",
        "Multi-tier Primary <-> @coordinator <-> @lead workstreams <-> Workers tree.",
        ("pyramid", "tree", "multi_tier", "org_chart", "hub_spoke", "workstream_pods"),
        coordinator=True,
        default_params=(("leads", 2), ("workers_per_lead", 2)),
    ),
    TopologySpec(
        "generator_critic", "Generator-critic", "dyadic",
        "Paired Maker <-> Blinded Verifier/Critic dyad iterating until oracle/rubric pass.",
        ("generatorcritic", "generator_critic_dyad", "maker_critic", "critic", "adversarial", "triad"),
        default_params=(("max_rounds", 3), ("blinded_critic", True)),
    ),
    TopologySpec(
        "iterative_refinement", "Iterative refinement", "loop",
        "Stateful metric-optimization loop: modify, benchmark, parse numeric metric, keep or revert.",
        ("iterative", "refinement", "metric_loop", "metric_optimization"),
        default_params=(("target_metric", None), ("patience_rounds", 2), ("direction", "max")),
    ),
    TopologySpec(
        "handoff", "Handoff (baton pass)", "peer",
        "Peer-to-peer control transfer with zero central coordinator bottleneck.",
        ("hand_off", "baton", "baton_pass", "decentralized"),
        default_params=(("peers", 3), ("baton_chain", True)),
    ),
    TopologySpec(
        "group_chat", "Group chat", "room",
        "Shared multi-specialist room coordinated by a round-robin or relevance speaker selector.",
        ("groupchat", "chat", "round_robin", "room", "research_council"),
        default_params=(("speaker_strategy", "round_robin"),),
    ),
    TopologySpec(
        "magentic", "Magentic dual-ledger", "adaptive",
        "Adaptive manager maintaining Task + Progress ledgers and replanning on stall/pushback.",
        ("magentic_ledger", "dual_ledger", "adaptive", "managed"),
        coordinator=True,
        default_params=(("stall_rounds", 2), ("max_rounds", 6)),
    ),
    TopologySpec(
        "blackboard", "Blackboard", "reactive",
        "Event-driven stigmergic coordination through subscribed memory facts.",
        ("stigmergy", "reactive", "event_driven", "subscribe_facts"),
        default_params=(("subscribe_facts_json", []),),
    ),
    TopologySpec(
        "hitl", "Human-in-the-loop", "human",
        "Declarative human pause/approve/steer ports at explicit stage transitions or risk thresholds.",
        ("human_in_the_loop", "human", "approval", "checkpoint", "policy_checkpoint"),
        requires_human=True,
        default_params=(("risk_threshold", DEFAULT_RISK_THRESHOLD), ("actions", ["pause", "approve", "steer"])),
    ),
)

TOPOLOGIES: dict[str, TopologySpec] = {spec.id: spec for spec in _SPECS}
TOPOLOGY_IDS: tuple[str, ...] = tuple(spec.id for spec in _SPECS)
CANONICAL_TOPOLOGIES: tuple[str, ...] = TOPOLOGY_IDS


def _alias_key(value: Any) -> str:
    text = str(value or "").strip().lower()
    if "--mode" in text:
        text = text.rsplit("--mode", 1)[-1].strip()
    text = text.lstrip("@").strip()
    text = re.sub(r"[\s\-/]+", "_", text)
    text = re.sub(r"_+", "_", text).strip("_")
    return text


def _build_aliases() -> dict[str, str]:
    table: dict[str, str] = {}
    for spec in _SPECS:
        table[_alias_key(spec.id)] = spec.id
        table[_alias_key(spec.title.split("/")[0])] = spec.id
        for alias in spec.aliases:
            table[_alias_key(alias)] = spec.id
    return table


ALIASES: dict[str, str] = _build_aliases()


# ── normalization & selection ────────────────────────────────────────────────
def normalize_topology(value: Any, *, strict: bool = True, default: str = "solo") -> str:
    """Resolve a mode name or alias to one of the 12 canonical topology ids.

    ``strict=True`` raises :class:`UnknownTopologyError` for an unknown mode;
    ``strict=False`` returns ``default`` instead.
    """
    key = _alias_key(value)
    if key == "auto":
        return default if default in TOPOLOGIES else "solo"
    if key in ALIASES:
        return ALIASES[key]
    if not strict:
        return default if default in TOPOLOGIES else "solo"
    raise UnknownTopologyError(
        f"unknown orchestration topology {value!r}; expected one of: {', '.join(TOPOLOGY_IDS)}"
    )


def coerce_topology(value: Any, default: str = "solo") -> str:
    """Non-raising normalization: unknown/empty modes fall back to ``default``."""
    return normalize_topology(value, strict=False, default=default)


def is_topology(value: Any) -> bool:
    return _alias_key(value) in ALIASES


def topology_spec(mode: Any) -> dict[str, Any]:
    """Return the JSON-serialisable spec for ``mode`` (raises on unknown)."""
    return TOPOLOGIES[normalize_topology(mode)].as_dict()


def list_topologies() -> list[dict[str, Any]]:
    """All 12 topology specs in canonical order."""
    return [TOPOLOGIES[tid].as_dict() for tid in TOPOLOGY_IDS]


def select_topology(
    goal: str = "",
    *,
    explicit: Any = "auto",
    task_count: int = 1,
    parallel_width: int = 1,
    coupling: float = 0.0,
    verification: bool = False,
    debate: bool = False,
    needs_triage: bool = False,
    tiers: int = 0,
    team_size: int = 1,
    unknown_environment: bool = False,
    has_metric_target: bool = False,
    requires_approval: bool = False,
    risk: float = 0.0,
    needs_handoff_chain: bool = False,
    has_facts_triggers: bool = False,
    risk_threshold: float = DEFAULT_RISK_THRESHOLD,
) -> dict[str, Any]:
    """Deterministic topology selection from the coupling/shape of a goal.

    An explicit mode always wins (unless it is ``auto``/empty). Otherwise the
    highest-priority matching signal decides, in this order: human risk/approval
    (``hitl``), metric objective (``iterative_refinement``), fact triggers
    (``blackboard``), unknown environment (``magentic``), front-door triage
    (``router``), deep team (``hierarchical``), baton chain (``handoff``),
    open deliberation (``group_chat``), verified maker/critic dyad
    (``generator_critic``), wide work (``parallel``), coupled chain
    (``sequential``), otherwise ``solo``.
    """
    if explicit not in (None, "", "auto"):
        mode = normalize_topology(explicit)
        return {
            "mode": mode,
            "topology": mode,
            "reason": "explicit",
            "explicit": True,
            "inputs": {"goal": str(goal or "")},
            "scores": {tid: (1.0 if tid == mode else 0.0) for tid in TOPOLOGY_IDS},
        }

    def _int(value: Any, default: int = 1) -> int:
        try:
            return int(value)
        except Exception:
            return default

    def _unit(value: Any) -> float:
        try:
            return min(1.0, max(0.0, float(value)))
        except Exception:
            return 0.0

    tasks = max(0, _int(task_count, 1))
    width = max(0, _int(parallel_width, 1))
    depth = max(0, _int(tiers, 0))
    team = max(1, _int(team_size, 1))
    coup = _unit(coupling)
    try:
        risk_v = _unit(risk)
    except Exception:
        risk_v = 0.0
    threshold = _unit(risk_threshold) if risk_threshold is not None else DEFAULT_RISK_THRESHOLD

    reasons: dict[str, str] = {}
    if requires_approval or risk_v >= threshold:
        mode, why = "hitl", "risk_or_approval_checkpoint"
    elif has_metric_target:
        mode, why = "iterative_refinement", "numeric_metric_target"
    elif has_facts_triggers:
        mode, why = "blackboard", "subscribed_facts_triggers"
    elif unknown_environment:
        mode, why = "magentic", "unknown_environment_needs_replan"
    elif needs_triage:
        mode, why = "router", "single_best_specialist_triage"
    elif depth >= 2 or team >= 8:
        mode, why = "hierarchical", "multi_tier_team"
    elif needs_handoff_chain:
        mode, why = "handoff", "decentralized_baton_chain"
    elif debate:
        mode, why = "group_chat", "multi_specialist_deliberation"
    elif verification and tasks <= 2 and width <= 2:
        mode, why = "generator_critic", "verified_maker_critic_dyad"
    elif (width >= 2 or tasks >= 2) and coup >= 0.75:
        mode, why = "sequential", "tightly_coupled_sequence"
    elif width >= 2 or tasks >= 2:
        mode, why = "parallel", "wide_decomposable_work"
    else:
        mode, why = "solo", "trivial_single_agent"
    reasons["selected"] = why
    scores = {tid: 0.0 for tid in TOPOLOGY_IDS}
    scores[mode] = 1.0
    return {
        "mode": mode,
        "topology": mode,
        "reason": why,
        "explicit": False,
        "inputs": {
            "goal": str(goal or ""),
            "task_count": tasks,
            "parallel_width": width,
            "coupling": coup,
            "verification": bool(verification),
            "debate": bool(debate),
            "needs_triage": bool(needs_triage),
            "tiers": depth,
            "team_size": team,
            "unknown_environment": bool(unknown_environment),
            "has_metric_target": bool(has_metric_target),
            "requires_approval": bool(requires_approval),
            "risk": risk_v,
            "needs_handoff_chain": bool(needs_handoff_chain),
            "has_facts_triggers": bool(has_facts_triggers),
            "risk_threshold": threshold,
        },
        "scores": scores,
    }


# ── generic plan helpers ─────────────────────────────────────────────────────
def _node(
    node_id: str,
    kind: str,
    role: str,
    stage: str,
    depends_on: Sequence[str] = (),
    *,
    label: str = "",
    **params: Any,
) -> dict[str, Any]:
    return {
        "id": str(node_id),
        "kind": str(kind),
        "role": str(role),
        "label": str(label or role.replace("_", " ").title() or node_id),
        "stage": str(stage),
        "depends_on": [str(d) for d in depends_on],
        "params": dict(params),
    }


def _stage(stage_id: str, kind: str, nodes: Sequence[dict[str, Any]], depends_on: Sequence[str] = ()) -> dict[str, Any]:
    return {
        "id": str(stage_id),
        "kind": str(kind),
        "nodes": [str(n["id"]) for n in nodes],
        "depends_on": [str(d) for d in depends_on],
    }


def _jsonable(value: Any) -> Any:
    return json.loads(json.dumps(value, ensure_ascii=False, default=str))


def _finalize_plan(
    mode: str,
    goal: str,
    nodes: list[dict[str, Any]],
    stages: list[dict[str, Any]],
    options: dict[str, Any] | None = None,
    *,
    feedback: list[dict[str, Any]] | None = None,
    requires_human: bool | None = None,
    coordinator: bool | None = None,
) -> dict[str, Any]:
    spec = TOPOLOGIES[mode]
    edges = [[src, node["id"]] for node in nodes for src in node.get("depends_on", [])]
    plan: dict[str, Any] = {
        "topology": mode,
        "mode": mode,
        "title": spec.title,
        "family": spec.family,
        "goal": str(goal or ""),
        "nodes": nodes,
        "stages": stages,
        "edges": edges,
        "feedback": list(feedback or []),
        "options": dict(options or {}),
        "coordinator": bool(spec.coordinator if coordinator is None else coordinator),
        "parallel": bool(spec.parallel),
        "requires_human": bool(spec.requires_human if requires_human is None else requires_human),
    }
    return _jsonable(plan)


def _name_list(value: Any, *, prefix: str, count: int, default_names: Sequence[str] | None = None) -> list[dict[str, Any]]:
    """Normalize a shard/peer/specialist list into ``[{"name","role","label","keywords"}]``."""
    defaults = list(default_names) if default_names else [f"{prefix}_{i + 1}" for i in range(max(1, count))]
    items: list[Any] = []
    if value is None:
        items = list(defaults)
    elif isinstance(value, bool):
        items = list(defaults)
    elif isinstance(value, int):
        items = [f"{prefix}_{i + 1}" for i in range(max(1, value))]
    elif isinstance(value, str):
        items = [value]
    elif isinstance(value, Mapping):
        items = [value]
    else:
        items = list(value)
        if not items:
            items = list(defaults)
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for idx, item in enumerate(items, start=1):
        if isinstance(item, Mapping):
            name = str(item.get("name") or item.get("id") or item.get("role") or f"{prefix}_{idx}").strip()
            role = str(item.get("role") or name)
            label = str(item.get("label") or name.replace("_", " ").title())
            keywords = [str(k) for k in _as_list(item.get("keywords"))]
        else:
            name = str(item or f"{prefix}_{idx}").strip()
            role = name
            label = name.lstrip("@").replace("_", " ").replace("-", " ").title()
            keywords = []
        if not name or name in seen:
            continue
        seen.add(name)
        out.append({"name": name, "role": role, "label": label, "keywords": keywords, "index": idx})
    return out


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        return list(value)
    return [value]


def _tokens(text: Any) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9]+", str(text or "").lower()) if len(t) >= 2]


def _title(text: str) -> str:
    return str(text or "").replace("_", " ").replace("-", " ").title()


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        if isinstance(value, bool):
            return int(value)
        return int(value)
    except Exception:
        return default


# ── plan builders: 1-6 ────────────────────────────────────────────────────────
def build_solo_plan(goal: str = "", **opts: Any) -> dict[str, Any]:
    node = _node("solo-1", "agent", "solo", "solo", tools="full", delegation_hops=0)
    stages = [_stage("solo", "single", [node])]
    options = {"delegation_hops": 0, "tools": "full", **opts}
    return _finalize_plan("solo", goal, [node], stages, options, coordinator=False)


def build_sequential_plan(goal: str = "", *, stages: Any = None, **opts: Any) -> dict[str, Any]:
    items: list[Any]
    if stages is None:
        items = ["execute"]
    elif isinstance(stages, int):
        items = [f"stage_{i + 1}" for i in range(max(1, stages))]
    elif isinstance(stages, str):
        items = [stages]
    else:
        items = list(stages) or ["execute"]
    nodes: list[dict[str, Any]] = []
    stage_rows: list[dict[str, Any]] = []
    names: list[str] = []
    prev_stage: list[str] = []
    prev_node: str = ""
    for idx, raw in enumerate(items, start=1):
        if isinstance(raw, Mapping):
            name = str(raw.get("name") or raw.get("id") or f"stage_{idx}")
            role = str(raw.get("role") or name)
            label = str(raw.get("label") or _title(name))
            extra = {k: v for k, v in raw.items() if k not in {"name", "id", "role", "label"}}
        else:
            name = str(raw or f"stage_{idx}")
            role = name
            label = _title(name)
            extra = {}
        sid = f"stage_{idx}"
        node = _node(
            f"seq-{idx}", "agent", role, sid,
            [prev_node] if prev_node else [],
            label=label,
            stage_name=name,
            passes="typed_artifact",
            input_from=prev_node,
            **extra,
        )
        nodes.append(node)
        stage_rows.append(_stage(sid, "stage", [node], prev_stage))
        names.append(name)
        prev_stage = [sid]
        prev_node = node["id"]
    options = {"artifact_flow": True, "stages": names, "stage_count": len(nodes), **opts}
    return _finalize_plan("sequential", goal, nodes, stage_rows, options, coordinator=False)


def build_parallel_plan(goal: str = "", *, shards: Any = None, gather_role: str = "synthesizer", **opts: Any) -> dict[str, Any]:
    items = _name_list(shards, prefix="shard", count=3)
    if not items:
        items = _name_list(None, prefix="shard", count=3)
    shard_nodes: list[dict[str, Any]] = []
    for idx, item in enumerate(items, start=1):
        shard_nodes.append(
            _node(f"shard-{idx}", "agent", item["role"], "fanout", label=item["label"], shard=item["name"])
        )
    gather = _node(
        "gather-1", "gather", gather_role, "gather",
        [n["id"] for n in shard_nodes],
        label=_title(gather_role), fanin=len(shard_nodes),
    )
    stages = [
        _stage("fanout", "fanout", shard_nodes),
        _stage("gather", "gather", [gather], ["fanout"]),
    ]
    options = {
        "fanout_width": len(shard_nodes),
        "gather": True,
        "shards": [n["role"] for n in shard_nodes],
        "gather_role": gather_role,
        **opts,
    }
    return _finalize_plan("parallel", goal, [*shard_nodes, gather], stages, options, coordinator=False)


def route_goal(goal: str = "", specialists: Any = None) -> dict[str, Any]:
    """Deterministically score specialists against a goal and pick the best match."""
    items = _name_list(specialists, prefix="specialist", count=1, default_names=["generalist"])
    goal_text = str(goal or "").lower()
    goal_tokens = set(_tokens(goal))
    scores: dict[str, float] = {}
    for item in items:
        name = item["name"]
        name_tokens = set(_tokens(name)) | set(_tokens(item["role"]))
        kw_tokens = {t for k in item["keywords"] for t in _tokens(k)}
        score = 0.0
        for token in goal_tokens & name_tokens:
            score += 2.0
        for token in goal_tokens & kw_tokens:
            score += 1.0
        if goal_text and name.lower().lstrip("@") and name.lower().lstrip("@") in goal_text:
            score += 3.0
        scores[name] = round(score, 4)
    best = ""
    best_score = -1.0
    for item in items:
        score = scores.get(item["name"], 0.0)
        if score > best_score:
            best, best_score = item["name"], score
    return {
        "specialist": best,
        "score": round(max(0.0, best_score), 4),
        "scores": scores,
        "candidates": [i["name"] for i in items],
        "reason": "keyword_relevance" if best_score > 0 else "fallback_first_specialist",
    }


def build_router_plan(goal: str = "", *, specialists: Any = None, **opts: Any) -> dict[str, Any]:
    items = _name_list(
        specialists, prefix="specialist", count=4,
        default_names=["generalist", "researcher", "builder", "verifier"],
    )
    names = [i["name"] for i in items]
    routing = route_goal(goal, items)
    chosen = routing["specialist"] or names[0]
    router = _node(
        "router-1", "router", "dispatcher", "triage",
        label="Intent Router",
        specialists=names,
        ownership_transfer="100%",
        goal=str(goal or ""),
    )
    target = _node(
        "specialist-1", "agent", chosen, "execute",
        ["router-1"],
        label=_title(chosen),
        specialist=chosen,
        ownership="100%",
        routed_from="router-1",
    )
    stages = [
        _stage("triage", "triage", [router]),
        _stage("execute", "execute", [target], ["triage"]),
    ]
    options = {
        "specialists": names,
        "selected": chosen,
        "routing": routing,
        "ownership_transfer": "100%",
        **opts,
    }
    return _finalize_plan("router", goal, [router, target], stages, options, coordinator=False)


def build_hierarchical_plan(
    goal: str = "",
    *,
    leads: Any = None,
    workers_per_lead: int = 2,
    **opts: Any,
) -> dict[str, Any]:
    lead_items = _name_list(leads, prefix="lead", count=2, default_names=["lead_1", "lead_2"])
    try:
        per_lead = max(0, int(workers_per_lead))
    except Exception:
        per_lead = 2
    coord = _node(
        "coord-1", "coordinator", "coordinator", "tier-0",
        label="Coordinator",
        leads=[i["name"] for i in lead_items],
    )
    lead_nodes: list[dict[str, Any]] = []
    worker_nodes: list[dict[str, Any]] = []
    tier1_stage_nodes: list[dict[str, Any]] = []
    for lidx, lead in enumerate(lead_items, start=1):
        lead_id = f"lead-{lidx}"
        worker_ids: list[str] = []
        for widx in range(1, per_lead + 1):
            worker_id = f"worker-{lidx}-{widx}"
            worker_name = f"{lead['name']}_worker_{widx}"
            worker = _node(
                worker_id, "worker", worker_name, "tier-2",
                [lead_id],
                label=_title(worker_name),
                workstream=f"ws-{lidx}",
                lead=lead_id,
            )
            worker_nodes.append(worker)
            worker_ids.append(worker_id)
        lead_node = _node(
            lead_id, "lead", lead["role"], "tier-1",
            ["coord-1"],
            label=lead["label"],
            workstream=f"ws-{lidx}",
            workers=worker_ids,
        )
        lead_nodes.append(lead_node)
        tier1_stage_nodes.append(lead_node)
    nodes = [coord, *lead_nodes, *worker_nodes]
    stages = [_stage("tier-0", "tier", [coord])]
    if lead_nodes:
        stages.append(_stage("tier-1", "tier", lead_nodes, ["tier-0"]))
    if worker_nodes:
        stages.append(_stage("tier-2", "tier", worker_nodes, ["tier-1"]))
    depth = 3 if worker_nodes else 2
    options = {
        "leads": [i["name"] for i in lead_items],
        "workers_per_lead": per_lead,
        "depth": depth,
        "tier_count": len(stages),
        **opts,
    }
    return _finalize_plan("hierarchical", goal, nodes, stages, options, coordinator=True)


def build_generator_critic_plan(
    goal: str = "",
    *,
    max_rounds: int = 3,
    generator_role: str = "maker",
    critic_role: str = "blinded_verifier",
    **opts: Any,
) -> dict[str, Any]:
    rounds = max(1, _safe_int(max_rounds, 3))
    gen = _node("generator-1", "agent", generator_role, "generate", label=_title(generator_role), produces="artifact")
    critic = _node(
        "critic-1", "critic", critic_role, "critique",
        ["generator-1"],
        label=_title(critic_role),
        blinded=True,
        rubric="oracle_or_rubric",
        verdict_required=True,
    )
    stages = [
        _stage("generate", "generate", [gen]),
        _stage("critique", "critique", [critic], ["generate"]),
    ]
    feedback = [{
        "from": "critic-1",
        "to": "generator-1",
        "until": "oracle_pass",
        "max_rounds": rounds,
    }]
    options = {"max_rounds": rounds, "oracle_required": True, "blinded_critic": True, **opts}
    return _finalize_plan(
        "generator_critic", goal, [gen, critic], stages, options,
        feedback=feedback, coordinator=False,
    )


# ── plan builders: 7-12 ───────────────────────────────────────────────────────
def build_iterative_refinement_plan(
    goal: str = "",
    *,
    target_metric: float | None = None,
    patience_rounds: int = 2,
    direction: str = "max",
    metric_pattern: str = "",
    benchmark_cmd: str = "",
    max_rounds: int = 0,
    initial_best: float | None = None,
    **opts: Any,
) -> dict[str, Any]:
    dir_n = str(direction or "max").strip().lower()
    if dir_n not in ("max", "min"):
        raise ValueError("direction must be 'max' or 'min'")
    patience = max(0, _safe_int(patience_rounds, 2))
    rounds = max(0, _safe_int(max_rounds, 0))
    try:
        target = None if target_metric is None else float(target_metric)
    except Exception:
        raise ValueError("target_metric must be numeric or None")
    try:
        init_best = None if initial_best is None else float(initial_best)
    except Exception:
        raise ValueError("initial_best must be numeric or None")
    baseline = _node(
        "baseline-1", "benchmark", "baseline_measure", "baseline",
        label="Baseline Benchmark",
        command=str(benchmark_cmd or ""),
        pattern=str(metric_pattern or ""),
    )
    modify = _node(
        "modify-1", "agent", "builder", "loop",
        ["baseline-1"],
        label="Modify",
        apply_patch=True,
        keep_or_revert=True,
    )
    benchmark = _node(
        "benchmark-1", "benchmark", "benchmark_runner", "loop",
        ["modify-1"],
        label="Benchmark",
        command=str(benchmark_cmd or ""),
        pattern=str(metric_pattern or ""),
        parse_metric=True,
    )
    decide = _node(
        "decide-1", "decider", "loop_controller", "loop",
        ["benchmark-1"],
        label="Keep or Revert",
        target_metric=target,
        patience_rounds=patience,
        direction=dir_n,
        keep_or_revert=True,
        initial_best=init_best,
    )
    stages = [
        _stage("baseline", "baseline", [baseline]),
        _stage("loop", "loop", [modify, benchmark, decide], ["baseline"]),
    ]
    loop_cap = rounds if rounds > 0 else (patience + 1 if patience > 0 else 0)
    feedback = [{
        "from": "decide-1",
        "to": "modify-1",
        "until": "target_met_or_plateau",
        "max_rounds": loop_cap,
    }]
    options = {
        "target_metric": target,
        "patience_rounds": patience,
        "direction": dir_n,
        "metric_pattern": str(metric_pattern or ""),
        "benchmark_cmd": str(benchmark_cmd or ""),
        "max_rounds": rounds,
        "initial_best": init_best,
        **opts,
    }
    return _finalize_plan(
        "iterative_refinement", goal, [baseline, modify, benchmark, decide], stages, options,
        feedback=feedback, coordinator=False,
    )


class HandoffBaton:
    """Decentralized baton state for the ``handoff`` topology (no coordinator)."""

    def __init__(self, peers: Iterable[Any] | str, *, start: str | None = None, context: Mapping[str, Any] | None = None) -> None:
        if peers is None or (isinstance(peers, str) and not peers.strip()):
            raise ValueError("handoff requires at least one peer")
        if isinstance(peers, (list, tuple, set)) and len(peers) == 0:
            raise ValueError("handoff requires at least one peer")
        items = _name_list(peers, prefix="peer", count=1)
        if not items:
            raise ValueError("handoff requires at least one peer")
        self.peers: list[str] = [i["name"] for i in items]
        self.current: str = str(start) if start else self.peers[0]
        if self.current not in self.peers:
            raise ValueError(f"start peer {self.current!r} is not in peers")
        self.context: dict[str, Any] = dict(context or {})
        self.history: list[dict[str, Any]] = []

    @property
    def hops(self) -> int:
        return len(self.history)

    def transfer(self, to: str, *, context: Mapping[str, Any] | None = None, note: str = "") -> dict[str, Any]:
        target = str(to or "").strip()
        if target not in self.peers:
            raise ValueError(f"handoff target {target!r} is not a known peer: {self.peers}")
        if target == self.current:
            raise ValueError(f"cannot hand off from {self.current!r} to itself")
        src = self.current
        merged = dict(self.context)
        if context:
            merged.update(dict(context))
        self.context = merged
        entry = {
            "hop": len(self.history) + 1,
            "from": src,
            "to": target,
            "note": str(note or ""),
            "context_keys": sorted(merged.keys()),
        }
        self.history.append(entry)
        self.current = target
        return entry

    def snapshot(self) -> dict[str, Any]:
        return {
            "peers": list(self.peers),
            "current": self.current,
            "hops": self.hops,
            "context": dict(self.context),
            "history": list(self.history),
            "coordinator": False,
        }


def build_handoff_plan(goal: str = "", *, peers: Any = None, **opts: Any) -> dict[str, Any]:
    items = _name_list(peers, prefix="peer", count=3, default_names=["researcher", "builder", "reviewer"])
    if not items:
        items = _name_list(3, prefix="peer", count=3, default_names=["researcher", "builder", "reviewer"])
    names = [i["name"] for i in items]
    nodes: list[dict[str, Any]] = []
    stages: list[dict[str, Any]] = []
    prev_node: str = ""
    prev_stage: list[str] = []
    for idx, item in enumerate(items, start=1):
        stage_id = f"handoff_{idx}"
        next_name = names[idx] if idx < len(names) else ""
        prev_name = names[idx - 2] if idx > 1 else ""
        node = _node(
            f"peer-{idx}", "peer", item["role"], stage_id,
            [prev_node] if prev_node else [],
            label=item["label"],
            baton_to=next_name,
            receives_from=prev_name,
            context_keys=[k for k in _as_list(item.get("context"))],
        )
        nodes.append(node)
        stages.append(_stage(stage_id, "handoff", [node], prev_stage))
        prev_node = node["id"]
        prev_stage = [stage_id]
    options = {
        "peers": names,
        "baton_chain": names,
        "decentralized": True,
        "coordinator": False,
        **opts,
    }
    return _finalize_plan("handoff", goal, nodes, stages, options, coordinator=False)


def select_speaker(
    peers: Any,
    turn: int,
    *,
    strategy: str = "round_robin",
    goal: str = "",
    relevance: Mapping[str, Any] | None = None,
    history: Sequence[str] | None = None,
) -> str:
    """Pick the next speaker for ``group_chat`` (deterministic)."""
    if peers is None or (isinstance(peers, str) and not peers.strip()):
        return ""
    if isinstance(peers, (list, tuple, set)) and len(peers) == 0:
        return ""
    items = _name_list(peers, prefix="speaker", count=1)
    names = [i["name"] for i in items]
    if not names:
        return ""
    strat = str(strategy or "round_robin").strip().lower()
    if strat not in ("round_robin", "relevance"):
        raise ValueError("speaker strategy must be 'round_robin' or 'relevance'")
    turn_i = max(0, _safe_int(turn, 0))
    if strat == "round_robin":
        return names[turn_i % len(names)]
    if relevance is not None:
        scores = {n: float(relevance.get(n, relevance.get(n.lstrip("@"), 0.0)) or 0.0) for n in names}
    else:
        scores = route_goal(goal, names)["scores"]
    recent = {str(x) for x in (history or [])[-2:]}
    candidates = [n for n in names if n not in recent] or names
    best = candidates[0]
    best_score = scores.get(best, 0.0)
    for name in candidates[1:]:
        score = scores.get(name, 0.0)
        if score > best_score:
            best, best_score = name, score
    return best


def build_group_chat_plan(
    goal: str = "",
    *,
    peers: Any = None,
    speaker_strategy: str = "round_robin",
    max_turns: int | None = None,
    **opts: Any,
) -> dict[str, Any]:
    strat = str(speaker_strategy or "round_robin").strip().lower()
    if strat not in ("round_robin", "relevance"):
        raise ValueError("speaker_strategy must be 'round_robin' or 'relevance'")
    items = _name_list(peers, prefix="speaker", count=3, default_names=["researcher", "builder", "critic"])
    selector = _node(
        "selector-1", "selector", "speaker_selector", "room",
        label="Speaker Selector",
        strategy=strat,
        goal=str(goal or ""),
    )
    speaker_nodes: list[dict[str, Any]] = []
    for idx, item in enumerate(items, start=1):
        speaker_nodes.append(
            _node(
                f"speaker-{idx}", "speaker", item["role"], "room",
                ["selector-1"],
                label=item["label"],
                speaker=item["name"],
                shared_room=True,
            )
        )
    turns = max(len(items), _safe_int(max_turns, 0) or len(items) * 2)
    stages = [_stage("room", "room", [selector, *speaker_nodes])]
    options = {
        "peers": [i["name"] for i in items],
        "speaker_strategy": strat,
        "max_turns": turns,
        "shared_room": True,
        **opts,
    }
    return _finalize_plan("group_chat", goal, [selector, *speaker_nodes], stages, options, coordinator=False)


def build_magentic_plan(
    goal: str = "",
    *,
    specialists: Any = None,
    stall_rounds: int = 2,
    max_rounds: int = 6,
    ledger_dir: str = "missions/<scope_id>/coordinator/",
    **opts: Any,
) -> dict[str, Any]:
    items = _name_list(specialists, prefix="specialist", count=3, default_names=["researcher", "builder", "verifier"])
    stall = max(0, _safe_int(stall_rounds, 2))
    rounds = max(1, _safe_int(max_rounds, 6))
    manager = _node(
        "manager-1", "manager", "coordinator", "plan",
        label="Magentic Manager",
        specialists=[i["name"] for i in items],
        ledger_dir=str(ledger_dir),
        replan_on_stall=True,
    )
    task_ledger = _node(
        "ledger-task", "ledger", "task_ledger", "plan",
        ["manager-1"],
        label="Task Ledger",
        file="task_ledger.json",
        fields=["facts", "assumptions", "plan"],
    )
    progress_ledger = _node(
        "ledger-progress", "ledger", "progress_ledger", "plan",
        ["manager-1"],
        label="Progress Ledger",
        file="progress_ledger.json",
        fields=["round", "stall_check", "next_specialist"],
    )
    action = _node(
        "specialist-1", "agent", "specialist", "act",
        ["manager-1", "ledger-task", "ledger-progress"],
        label="Next Specialist",
        stall_rounds=stall,
    )
    check = _node(
        "stall-check-1", "gate", "stall_check", "check",
        ["specialist-1"],
        label="Stall Check",
        stall_rounds=stall,
        replan_on_stall=True,
    )
    stages = [
        _stage("plan", "plan", [manager, task_ledger, progress_ledger]),
        _stage("act", "act", [action], ["plan"]),
        _stage("check", "check", [check], ["act"]),
    ]
    feedback = [{
        "from": "stall-check-1",
        "to": "manager-1",
        "until": "stall_replan",
        "max_rounds": rounds,
    }]
    options = {
        "specialists": [i["name"] for i in items],
        "stall_rounds": stall,
        "max_rounds": rounds,
        "ledger_dir": str(ledger_dir),
        "dual_ledger": True,
        "replan_on_stall": True,
        **opts,
    }
    return _finalize_plan(
        "magentic", goal, [manager, task_ledger, progress_ledger, action, check], stages, options,
        feedback=feedback, coordinator=True,
    )


def normalize_blackboard_triggers(triggers: Any = None) -> list[dict[str, Any]]:
    """Normalize ``subscribe_facts_json`` into ``[{"pattern":..., "agents": [...]}]``."""
    default = [{"pattern": "goal.*", "agents": ["researcher", "builder", "verifier"]}]
    if triggers is None:
        return default
    entries: list[Any]
    if isinstance(triggers, Mapping):
        if "agents" in triggers or "pattern" in triggers or "fact" in triggers:
            entries = [triggers]
        else:
            entries = [{"pattern": k, "agents": v} for k, v in triggers.items()]
    elif isinstance(triggers, str):
        entries = [{"pattern": triggers, "agents": ["researcher", "builder", "verifier"]}]
    else:
        entries = list(triggers)
        if not entries:
            return []
    out: list[dict[str, Any]] = []
    for raw in entries:
        if isinstance(raw, Mapping):
            pattern = str(raw.get("pattern") or raw.get("fact") or raw.get("match") or "*").strip() or "*"
            agents = [str(a).strip() for a in _as_list(raw.get("agents") or raw.get("subscribers") or raw.get("notify")) if str(a).strip()]
        else:
            pattern = str(raw or "*").strip() or "*"
            agents = []
        out.append({"pattern": pattern, "agents": agents})
    return out


def blackboard_matches(triggers: Any, fact_key: str) -> list[str]:
    """Return the ordered, deduped agents subscribed to ``fact_key``."""
    key = str(fact_key or "")
    matched: list[str] = []
    for entry in normalize_blackboard_triggers(triggers):
        pattern = entry["pattern"]
        hit = (
            pattern == "*"
            or pattern == key
            or fnmatch.fnmatchcase(key, pattern)
            or (pattern.endswith(".*") and key.startswith(pattern[:-1]))
        )
        if hit:
            for agent in entry["agents"]:
                if agent not in matched:
                    matched.append(agent)
    return matched


def blackboard_triggers_for_fact(triggers: Any, fact_key: str) -> dict[str, Any]:
    """Detail which patterns and agents a published fact wakes up."""
    key = str(fact_key or "")
    patterns: list[str] = []
    agents: list[str] = []
    for entry in normalize_blackboard_triggers(triggers):
        pattern = entry["pattern"]
        hit = (
            pattern == "*"
            or pattern == key
            or fnmatch.fnmatchcase(key, pattern)
            or (pattern.endswith(".*") and key.startswith(pattern[:-1]))
        )
        if hit:
            patterns.append(pattern)
            for agent in entry["agents"]:
                if agent not in agents:
                    agents.append(agent)
    return {"fact": key, "patterns": patterns, "agents": agents, "triggered": bool(agents)}


def build_blackboard_plan(goal: str = "", *, facts_triggers: Any = None, max_rounds: int = 6, **opts: Any) -> dict[str, Any]:
    triggers = normalize_blackboard_triggers(facts_triggers)
    subscribers: list[str] = []
    subs_by_agent: dict[str, list[str]] = {}
    for entry in triggers:
        for agent in entry["agents"]:
            if agent not in subscribers:
                subscribers.append(agent)
            subs_by_agent.setdefault(agent, [])
            if entry["pattern"] not in subs_by_agent[agent]:
                subs_by_agent[agent].append(entry["pattern"])
    board = _node(
        "blackboard-1", "blackboard", "shared_memory", "board",
        label="Blackboard",
        subscribe_facts_json=triggers,
        reactive=True,
    )
    sub_nodes: list[dict[str, Any]] = []
    for idx, agent in enumerate(subscribers, start=1):
        sub_nodes.append(
            _node(
                f"subscriber-{idx}", "subscriber", agent, "react",
                ["blackboard-1"],
                label=_title(agent),
                subscriptions=list(subs_by_agent.get(agent, [])),
                pattern_triggers=True,
            )
        )
    stages = [_stage("board", "board", [board])]
    if sub_nodes:
        stages.append(_stage("react", "react", sub_nodes, ["board"]))
    options = {
        "subscribe_facts_json": triggers,
        "subscribers": subscribers,
        "max_rounds": max(1, _safe_int(max_rounds, 6)),
        "reactive": True,
        **opts,
    }
    return _finalize_plan("blackboard", goal, [board, *sub_nodes], stages, options, coordinator=False)


def checkpoint_action(risk: float = 0.0, *, risk_threshold: float = DEFAULT_RISK_THRESHOLD, force: bool = False) -> dict[str, Any]:
    """Decide whether a HITL checkpoint needs a human or can auto-approve."""
    try:
        risk_v = float(risk)
    except Exception:
        risk_v = 0.0
    try:
        threshold = float(risk_threshold)
    except Exception:
        threshold = DEFAULT_RISK_THRESHOLD
    requires = bool(force or risk_v >= threshold)
    return {
        "action": "pause" if requires else "auto_approve",
        "requires_human": requires,
        "risk": round(risk_v, 6),
        "risk_threshold": round(threshold, 6),
    }


def build_hitl_plan(
    goal: str = "",
    *,
    stages: Any = None,
    checkpoints: Any = None,
    risk_threshold: float = DEFAULT_RISK_THRESHOLD,
    actions: Any = None,
    **opts: Any,
) -> dict[str, Any]:
    if stages is None:
        stage_names = ["plan", "execute"]
    elif isinstance(stages, str):
        stage_names = [stages]
    elif isinstance(stages, int):
        stage_names = [f"stage_{i + 1}" for i in range(max(1, stages))]
    else:
        stage_names = [str(s) for s in stages] or ["plan", "execute"]
    if checkpoints is None:
        gated = list(stage_names)
    elif isinstance(checkpoints, str):
        gated = [checkpoints]
    else:
        gated = [str(c) for c in checkpoints]
    acts = [str(a) for a in _as_list(actions)] or ["pause", "approve", "steer"]
    try:
        threshold = float(risk_threshold)
    except Exception:
        threshold = DEFAULT_RISK_THRESHOLD
    nodes: list[dict[str, Any]] = []
    stage_rows: list[dict[str, Any]] = []
    prev_node = ""
    prev_stage: list[str] = []
    for idx, name in enumerate(stage_names, start=1):
        work_stage = f"stage_{idx}"
        work = _node(
            f"work-{idx}", "agent", name, work_stage,
            [prev_node] if prev_node else [],
            label=_title(name),
            stage_name=name,
        )
        nodes.append(work)
        stage_rows.append(_stage(work_stage, "work", [work], prev_stage))
        prev_node, prev_stage = work["id"], [work_stage]
        if name in gated:
            gate_stage = f"gate_{idx}"
            gate = _node(
                f"gate-{idx}", "checkpoint", "human", gate_stage,
                [work["id"]],
                label=f"Human Checkpoint ({_title(name)})",
                checkpoint_for=name,
                actions=acts,
                risk_threshold=threshold,
                auto_approve_below=threshold,
            )
            nodes.append(gate)
            stage_rows.append(_stage(gate_stage, "checkpoint", [gate], prev_stage))
            prev_node, prev_stage = gate["id"], [gate_stage]
    options = {
        "stages": stage_names,
        "checkpoints": gated,
        "risk_threshold": threshold,
        "actions": acts,
        "auto_approve_below": threshold,
        **opts,
    }
    has_gate = any(n["kind"] == "checkpoint" for n in nodes)
    return _finalize_plan("hitl", goal, nodes, stage_rows, options, coordinator=False, requires_human=has_gate)


PLAN_BUILDERS = {
    "solo": build_solo_plan,
    "sequential": build_sequential_plan,
    "parallel": build_parallel_plan,
    "router": build_router_plan,
    "hierarchical": build_hierarchical_plan,
    "generator_critic": build_generator_critic_plan,
    "iterative_refinement": build_iterative_refinement_plan,
    "handoff": build_handoff_plan,
    "group_chat": build_group_chat_plan,
    "magentic": build_magentic_plan,
    "blackboard": build_blackboard_plan,
    "hitl": build_hitl_plan,
}


def build_execution_plan(mode: Any, *, goal: str = "", **options: Any) -> dict[str, Any]:
    """Build the execution plan for any of the 12 topologies (aliases accepted)."""
    tid = normalize_topology(mode)
    builder = PLAN_BUILDERS[tid]
    return builder(goal, **options)


# ── plan validation, ordering, and telemetry ─────────────────────────────────
def topological_order(plan_or_nodes: Mapping[str, Any] | Sequence[Mapping[str, Any]]) -> list[str]:
    """Deterministic Kahn topological order of node ids (stable by declaration order)."""
    nodes = list(plan_or_nodes.get("nodes", []) if isinstance(plan_or_nodes, Mapping) else plan_or_nodes)
    order_index = {str(n["id"]): i for i, n in enumerate(nodes) if isinstance(n, Mapping) and "id" in n}
    emitted = _kahn_order(nodes, order_index)
    for nid in order_index:
        if nid not in emitted:
            emitted.append(nid)
    return emitted


def _kahn_order(nodes: Sequence[Mapping[str, Any]], order_index: Mapping[str, int]) -> list[str]:
    indegree: dict[str, int] = {nid: 0 for nid in order_index}
    children: dict[str, list[str]] = {nid: [] for nid in order_index}
    for n in nodes:
        if not isinstance(n, Mapping) or "id" not in n:
            continue
        nid = str(n["id"])
        for dep in n.get("depends_on", []) or []:
            dep_s = str(dep)
            if dep_s in children and dep_s != nid:
                children[dep_s].append(nid)
                indegree[nid] += 1
    ready = sorted([nid for nid, deg in indegree.items() if deg == 0], key=lambda x: order_index[x])
    out: list[str] = []
    while ready:
        cur = ready.pop(0)
        out.append(cur)
        for child in sorted(children[cur], key=lambda x: order_index[x]):
            indegree[child] -= 1
            if indegree[child] == 0:
                ready.append(child)
        ready.sort(key=lambda x: order_index[x])
    return out


def validate_plan(plan: Mapping[str, Any]) -> dict[str, Any]:
    """Check ids, dependencies, stages, acyclicity and JSON-serialisability."""
    errors: list[str] = []
    if not isinstance(plan, Mapping):
        return {"ok": False, "errors": ["plan is not a mapping"]}
    mode = plan.get("mode") or plan.get("topology")
    if mode not in TOPOLOGIES:
        errors.append(f"unknown mode {mode!r}")
    nodes = plan.get("nodes")
    if not isinstance(nodes, list) or not nodes:
        errors.append("plan has no nodes")
        return {"ok": False, "errors": errors}
    ids: list[str] = []
    for node in nodes:
        if not isinstance(node, Mapping) or "id" not in node:
            errors.append("node without id")
            continue
        nid = str(node["id"])
        if nid in ids:
            errors.append(f"duplicate node id {nid!r}")
        ids.append(nid)
    id_set = set(ids)
    for node in nodes:
        if not isinstance(node, Mapping) or "id" not in node:
            continue
        nid = str(node["id"])
        for dep in node.get("depends_on", []) or []:
            dep_s = str(dep)
            if dep_s == nid:
                errors.append(f"node {nid!r} depends on itself")
            elif dep_s not in id_set:
                errors.append(f"node {nid!r} depends on unknown node {dep_s!r}")
    stages = plan.get("stages") or []
    stage_ids: list[str] = []
    for st in stages:
        if not isinstance(st, Mapping) or "id" not in st:
            errors.append("stage without id")
            continue
        sid = str(st["id"])
        if sid in stage_ids:
            errors.append(f"duplicate stage id {sid!r}")
        stage_ids.append(sid)
        for nid in st.get("nodes", []) or []:
            if str(nid) not in id_set:
                errors.append(f"stage {sid!r} references unknown node {nid!r}")
    for node in nodes:
        if isinstance(node, Mapping) and node.get("stage") and str(node.get("stage")) not in stage_ids:
            errors.append(f"node {node.get('id')!r} references unknown stage {node.get('stage')!r}")
    for st in stages:
        if isinstance(st, Mapping):
            for dep in st.get("depends_on", []) or []:
                if str(dep) not in stage_ids:
                    errors.append(f"stage {st.get('id')!r} depends on unknown stage {dep!r}")
    # cycle check: Kahn must emit every node; any leftover means a cycle.
    ordered = _kahn_order(nodes, {str(n["id"]): i for i, n in enumerate(nodes) if isinstance(n, Mapping) and "id" in n})
    if len(ordered) != len(ids) or set(ordered) != id_set:
        errors.append("plan contains a dependency cycle")
    # edges should mirror depends_on.
    expected_edges = {f"{dep}->{n['id']}" for n in nodes if isinstance(n, Mapping) for dep in (n.get("depends_on") or [])}
    actual_edges = {f"{e[0]}->{e[1]}" for e in (plan.get("edges") or []) if isinstance(e, (list, tuple)) and len(e) == 2}
    if expected_edges != actual_edges:
        errors.append("edges do not match depends_on")
    try:
        json.dumps(plan)
    except Exception as exc:  # pragma: no cover - defensive
        errors.append(f"plan is not JSON-serialisable: {exc}")
    return {"ok": not errors, "errors": errors}


def compute_critical_telemetry(
    plan: Mapping[str, Any],
    step_counts: Mapping[str, Any] | None = None,
    *,
    default_steps: float = 1.0,
) -> dict[str, Any]:
    """Compute ``critical_steps``, ``total_steps`` and ``parallel_speedup_factor``.

    ``step_counts`` maps node id -> numeric steps (agent tool-call/step weight).
    Missing nodes use ``default_steps``. Uses the DAG longest weighted path:
    ``critical_steps = max(distance)`` along dependencies, and
    ``parallel_speedup_factor = total_steps / critical_steps``.
    """
    nodes = [n for n in (plan.get("nodes") or []) if isinstance(n, Mapping) and "id" in n]
    counts = dict(step_counts or {})
    try:
        fallback = max(0.0, float(default_steps))
    except Exception:
        fallback = 1.0
    weights: dict[str, float] = {}
    for node in nodes:
        nid = str(node["id"])
        raw = counts.get(nid, counts.get(node.get("role"), fallback))
        try:
            w = float(raw)
        except Exception:
            w = fallback
        weights[nid] = max(0.0, w)
    order = topological_order(plan)
    preds: dict[str, list[str]] = {nid: [] for nid in weights}
    for node in nodes:
        nid = str(node["id"])
        for dep in node.get("depends_on", []) or []:
            if str(dep) in preds:
                preds[nid].append(str(dep))
    dist: dict[str, float] = {}
    prev: dict[str, str | None] = {}
    for nid in order:
        if nid not in weights:
            continue
        best_d = 0.0
        best_p: str | None = None
        for p in preds.get(nid, []):
            if dist.get(p, 0.0) > best_d:
                best_d = dist[p]
                best_p = p
        dist[nid] = best_d + weights[nid]
        prev[nid] = best_p
    total = sum(weights.values())
    critical = max(dist.values()) if dist else 0.0
    critical_path: list[str] = []
    if dist:
        tail = max(dist, key=lambda k: (dist[k], -order.index(k)))
        seen: set[str] = set()
        cur: str | None = tail
        while cur is not None and cur not in seen:
            seen.add(cur)
            critical_path.append(cur)
            cur = prev.get(cur)
        critical_path.reverse()
    speedup = (total / critical) if critical > _EPS else 0.0
    return {
        "mode": str(plan.get("mode") or plan.get("topology") or ""),
        "node_count": len(nodes),
        "total_steps": round(total, 4),
        "critical_steps": round(critical, 4),
        "parallel_speedup_factor": round(speedup, 4),
        "critical_path": critical_path,
        "node_steps": {k: round(v, 4) for k, v in weights.items()},
    }


critical_telemetry = compute_critical_telemetry
plan_critical_telemetry = compute_critical_telemetry


# ── iterative refinement: metric parsing + keep/revert loop ──────────────────
_NUM = r"(-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:[eE][+-]?\d+)?)"
_METRIC_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?:metric|score|value|result|latency|throughput|accuracy|loss|benchmark|tokens_per_sec|toks/s)\s*[=:]\s*" + _NUM,
        re.I,
    ),
    re.compile(_NUM + r"\s*(?:ms|us|µs|ns|tok/s|tokens/s|ops/s|img/s|GB/s)\b", re.I),
    re.compile(r"^\s*" + _NUM + r"\s*$"),
    re.compile(_NUM),
)


def _to_float(value: Any) -> float | None:
    try:
        if isinstance(value, bool):
            return None
        num = float(str(value).replace(",", "").strip())
    except Exception:
        return None
    if num != num or num in (float("inf"), float("-inf")):
        return None
    return num


def parse_metric(output: Any, pattern: str | None = None) -> float | None:
    """Parse a numeric metric from command/benchmark output.

    With ``pattern`` (regex), uses the first capture group if present, else the
    whole match. Without a pattern, tries ``name=value``, ``value unit``, a bare
    number, and finally the last number in the text. Returns ``None`` if nothing
    numeric exists.
    """
    text = str(output or "")
    if not text.strip():
        return None
    if pattern:
        try:
            match = re.search(pattern, text, re.I)
        except re.error:
            match = None
        if not match:
            return None
        raw = match.group(1) if match.groups() else match.group(0)
        return _to_float(raw)
    for rx in _METRIC_PATTERNS:
        match = rx.search(text)
        if match:
            raw = match.group(1) if match.groups() else match.group(0)
            num = _to_float(raw)
            if num is not None:
                return num
    return None


class IterativeRefinementLoop:
    """Stateful keep/revert loop for ``iterative_refinement``.

    Rounds call :meth:`consider` with the measured metric value. The best value is
    kept; any non-improving round must be reverted. The loop stops on
    ``target_met``, after ``patience_rounds`` consecutive non-improving rounds
    (``0`` = unlimited patience), or at ``max_rounds`` (``0`` = no cap).
    """

    def __init__(
        self,
        *,
        target_metric: float | None = None,
        patience_rounds: int = 2,
        direction: str = "max",
        max_rounds: int = 0,
        initial_best: float | None = None,
    ) -> None:
        dir_n = str(direction or "max").strip().lower()
        if dir_n not in ("max", "min"):
            raise ValueError("direction must be 'max' or 'min'")
        self.direction = dir_n
        self.target_metric = _to_float(target_metric) if target_metric is not None else None
        if target_metric is not None and self.target_metric is None:
            raise ValueError("target_metric must be numeric or None")
        self.patience_rounds = max(0, _safe_int(patience_rounds, 2))
        self.max_rounds = max(0, _safe_int(max_rounds, 0))
        self.best: float | None = _to_float(initial_best) if initial_best is not None else None
        self.round = 0
        self.no_improve = 0
        self.history: list[dict[str, Any]] = []
        self.stop_reason = ""

    @property
    def stopped(self) -> bool:
        return bool(self.stop_reason)

    def is_better(self, value: float, best: float) -> bool:
        if self.direction == "min":
            return value < best - _EPS
        return value > best + _EPS

    def target_met(self, best: float | None = None) -> bool:
        cur = self.best if best is None else best
        if cur is None or self.target_metric is None:
            return False
        if self.direction == "min":
            return cur <= self.target_metric + _EPS
        return cur >= self.target_metric - _EPS

    def consider(self, value: Any, *, note: str = "") -> dict[str, Any]:
        """Record one round's measured value and decide keep vs revert."""
        self.round += 1
        num = _to_float(value)
        improved = False
        kept = False
        if num is None:
            self.no_improve += 1
            best = self.best
        elif self.best is None or self.is_better(num, self.best):
            self.best = num
            best = num
            improved = True
            kept = True
            self.no_improve = 0
        else:
            best = self.best
            self.no_improve += 1
        stop_reason = ""
        if self.target_met(best):
            stop_reason = "target_met"
        elif self.max_rounds > 0 and self.round >= self.max_rounds:
            stop_reason = "max_rounds"
        elif self.patience_rounds > 0 and self.no_improve >= self.patience_rounds:
            stop_reason = "plateau"
        if stop_reason:
            self.stop_reason = stop_reason
        result = {
            "round": self.round,
            "value": num,
            "best": best,
            "kept": kept,
            "reverted": not kept,
            "improved": improved,
            "no_improve": self.no_improve,
            "target_metric": self.target_metric,
            "patience_rounds": self.patience_rounds,
            "direction": self.direction,
            "target_met": self.target_met(best),
            "stop_reason": stop_reason,
            "stop": bool(stop_reason),
            "note": str(note or ""),
        }
        self.history.append(result)
        return result

    def snapshot(self) -> dict[str, Any]:
        return {
            "best": self.best,
            "rounds_run": self.round,
            "kept_rounds": sum(1 for h in self.history if h["kept"]),
            "reverted_rounds": sum(1 for h in self.history if h["reverted"]),
            "stop_reason": self.stop_reason,
            "target_metric": self.target_metric,
            "target_met": self.target_met(),
            "patience_rounds": self.patience_rounds,
            "direction": self.direction,
            "history": list(self.history),
        }


def run_iterative_refinement(
    values: Iterable[Any],
    *,
    target_metric: float | None = None,
    patience_rounds: int = 2,
    direction: str = "max",
    max_rounds: int = 0,
    initial_best: float | None = None,
) -> dict[str, Any]:
    """Deterministically replay metric values through the keep/revert loop."""
    loop = IterativeRefinementLoop(
        target_metric=target_metric,
        patience_rounds=patience_rounds,
        direction=direction,
        max_rounds=max_rounds,
        initial_best=initial_best,
    )
    for value in values:
        if loop.stopped:
            break
        loop.consider(value)
    return loop.snapshot()


__all__ = [
    "DEFAULT_RISK_THRESHOLD",
    "UnknownTopologyError",
    "TopologySpec",
    "TOPOLOGIES",
    "TOPOLOGY_IDS",
    "CANONICAL_TOPOLOGIES",
    "ALIASES",
    "normalize_topology",
    "coerce_topology",
    "is_topology",
    "topology_spec",
    "list_topologies",
    "select_topology",
    "build_execution_plan",
    "PLAN_BUILDERS",
    "build_solo_plan",
    "build_sequential_plan",
    "build_parallel_plan",
    "build_router_plan",
    "build_hierarchical_plan",
    "build_generator_critic_plan",
    "build_iterative_refinement_plan",
    "build_handoff_plan",
    "build_group_chat_plan",
    "build_magentic_plan",
    "build_blackboard_plan",
    "build_hitl_plan",
    "route_goal",
    "select_speaker",
    "HandoffBaton",
    "normalize_blackboard_triggers",
    "blackboard_matches",
    "blackboard_triggers_for_fact",
    "checkpoint_action",
    "topological_order",
    "validate_plan",
    "compute_critical_telemetry",
    "critical_telemetry",
    "plan_critical_telemetry",
    "parse_metric",
    "IterativeRefinementLoop",
    "run_iterative_refinement",
]
