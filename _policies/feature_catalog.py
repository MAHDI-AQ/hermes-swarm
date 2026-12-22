"""CI-verified master feature catalog for hermes-swarm v28 (Wave 28.6A).

One structured registry of every v28 orchestration mode, workflow, ``.swarm/`` file,
slash command, domain pack, tool and skill, grouped under the six top-level user
intents.  The catalog is deliberately dependency-free and import-light so
``hive_scope(action='capabilities', intent=..., query=...)`` can answer in well
under 5 ms without touching SQLite or the network.

Completeness is enforced by ``tests/test_v28_06a_interaction_modes.py``:
every manifest command/tool, built-in workflow, built-in domain pack, cascade
``.swarm/`` directory, config choice and pre-llm directive family has an entry.
"""

from __future__ import annotations

import re
from typing import Any, Iterable, Mapping

CATALOG_VERSION = 1

#: The six canonical top-level intents (id, label, summary, keywords).
INTENT_DEFINITIONS: tuple[dict[str, Any], ...] = (
    {
        "id": "code_ssh_architecture",
        "label": "Code & SSH/Architecture",
        "summary": "Build, fix, refactor, test, benchmark and ship code locally or on remote SSH devboxes; design architecture and repositories.",
        "keywords": ("code", "ssh", "devbox", "architecture", "refactor", "test", "debug", "repo", "build", "benchmark"),
    },
    {
        "id": "devops_incidents",
        "label": "DevOps & Incidents",
        "summary": "CI/CD, infrastructure-as-code, containers, cloud operations, security hardening and live incident response.",
        "keywords": ("devops", "ci", "cd", "incident", "sre", "docker", "kubernetes", "terraform", "security", "deploy"),
    },
    {
        "id": "research_synthesis",
        "label": "Research & Synthesis",
        "summary": "Gather sources, investigate unknowns, analyse evidence and synthesize decision-ready briefs.",
        "keywords": ("research", "synthesis", "sources", "analysis", "brief", "literature", "investigate", "compare"),
    },
    {
        "id": "decide_debate",
        "label": "Decide & Debate",
        "summary": "Deliberate competing options, adversarial review, councils, pre-mortems, risk and compliance trade-offs.",
        "keywords": ("decide", "debate", "council", "delphi", "premortem", "adversarial", "risk", "legal", "compliance"),
    },
    {
        "id": "write_document_craft",
        "label": "Write & Document Craft",
        "summary": "Draft, edit, redline and audit prose, docs, slides, spreadsheets, localization and creative assets.",
        "keywords": ("write", "document", "docs", "copy", "edit", "docx", "xlsx", "pptx", "translate", "localize"),
    },
    {
        "id": "organize_customize",
        "label": "Organize & Customize",
        "summary": "Configure .swarm/ files, roles, rubrics, memory/wiki, interaction modes, team profiles and swarm orchestration.",
        "keywords": ("organize", "customize", "configure", "swarm", "mode", "profile", "roles", "wiki", "memory", "init"),
    },
)

INTENTS: tuple[dict[str, Any], ...] = tuple(dict(item) for item in INTENT_DEFINITIONS)
INTENT_IDS: tuple[str, ...] = tuple(item["id"] for item in INTENTS)
INTENT_LABELS: dict[str, str] = {item["id"]: item["label"] for item in INTENTS}


def _feature(
    fid: str,
    kind: str,
    intent: str,
    title: str,
    summary: str,
    keywords: Iterable[str],
    invocation: str,
    *,
    status: str = "stable",
) -> dict[str, Any]:
    return {
        "id": fid,
        "kind": kind,
        "intent": intent,
        "title": title,
        "summary": summary,
        "keywords": tuple(str(k).strip().lower() for k in keywords if str(k).strip()),
        "invocation": invocation,
        "status": status,
    }


_FEATURES: list[dict[str, Any]] = []


def _add(*items: dict[str, Any]) -> None:
    _FEATURES.extend(items)


# ── interaction, activation and orchestration modes ──────────────────────────
_add(
    _feature(
        "mode:interaction:pyramid", "mode", "organize_customize",
        "Pyramid interaction mode (default)",
        "Human interaction stays strictly User <-> Primary <-> @coordinator; subagents never message the human directly; needs_you only on genuine ambiguity or Tier-3 approvals.",
        ("pyramid", "interaction", "default", "human", "chain", "coordinator", "needs_you"),
        "interaction_mode: pyramid (default) | /swarm --pyramid",
    ),
    _feature(
        "mode:interaction:room", "mode", "organize_customize",
        "Room interaction mode (opt-in)",
        "Unlocks direct human/group interaction with any agent and specialists: /swarm say @<agent|all> <msg>, quote-replies and the live group composer.",
        ("room", "group", "interaction", "say", "direct", "human", "specialists"),
        "interaction_mode: room | /swarm --room | /swarm say @agent <msg>",
    ),
    _feature(
        "mode:proactive:smart", "mode", "organize_customize",
        "Proactive suggestions: smart",
        "Primary pitches 2-3 concrete options only when a request is open-ended or ambiguous, using hive_scope(action='capabilities').",
        ("proactive", "suggestions", "smart", "pitch", "options", "concierge"),
        "proactive_suggestions: smart",
    ),
    _feature(
        "mode:proactive:frequent", "mode", "organize_customize",
        "Proactive suggestions: frequent",
        "Primary proactively offers 2-3 concrete options at most turns.",
        ("proactive", "suggestions", "frequent", "pitch", "options", "concierge"),
        "proactive_suggestions: frequent",
    ),
    _feature(
        "mode:proactive:off", "mode", "organize_customize",
        "Proactive suggestions: off (default)",
        "Primary makes no proactive option pitches and executes requests directly.",
        ("proactive", "suggestions", "off", "quiet", "no-pitch"),
        "proactive_suggestions: off",
    ),
)

for _act, _desc in (
    ("dynamic", "Dynamic activation: matches explicit launch requests; stays dormant on simple chats."),
    ("explicit", "Explicit activation requires a tool/command launch request."),
    ("slash_only", "Slash-only activation requires /swarm."),
    ("off", "Swarm activation disabled for the session."),
):
    _add(
        _feature(
            f"mode:activation:{_act}", "mode", "organize_customize",
            f"Activation mode: {_act}", _desc,
            ("activation", _act, "opt-in", "swarm"),
            f"activation_mode: {_act}",
        )
    )

for _bfa, _desc in (
    ("warn", "Advise when an explicit budget hits 100% without pausing workers or Primary."),
    ("pause_workers", "Pause workers at 100% of an explicit budget while keeping Primary control tools unlocked (default)."),
    ("pause_all", "Pause all non-settlement tools at 100% of an explicit budget; Primary control tools remain unlocked."),
):
    _add(
        _feature(
            f"mode:budget_freeze_action:{_bfa}", "mode", "organize_customize",
            f"Budget freeze action: {_bfa}", _desc,
            ("budget", "freeze", "limit", _bfa, "pause", "unfreeze"),
            f"budget_freeze_action: {_bfa}",
        )
    )

_TOPOLOGY_DESCRIPTIONS: dict[str, tuple[str, str, str]] = {
    # choice -> (intent, title, summary)
    "auto": ("organize_customize", "Topology: auto", "Pick the orchestration topology from the goal and coupling shape."),
    "hub_spoke": ("code_ssh_architecture", "Topology: hub_spoke", "Coordinator fans out to independent workers and gathers results."),
    "workstream_pods": ("code_ssh_architecture", "Topology: workstream_pods", "Disjoint workstream pods with local leads and shared integration."),
    "pipeline": ("code_ssh_architecture", "Topology: pipeline", "Sequential staged pipeline handing artifacts forward."),
    "adversarial": ("decide_debate", "Topology: adversarial", "Paired maker and adversarial critic iterate until verified."),
    "research_council": ("research_synthesis", "Topology: research_council", "Parallel researchers debate and synthesize a decision-ready brief."),
    "minimal": ("organize_customize", "Topology: minimal", "Smallest viable team for a narrow task."),
    "managed": ("organize_customize", "Topology: managed", "Coordinator-managed dynamic team with explicit ledger."),
    "triad": ("code_ssh_architecture", "Topology: triad", "Builder, verifier and integrator three-seat team."),
}
for _topo, (_intent, _title, _summary) in _TOPOLOGY_DESCRIPTIONS.items():
    _add(
        _feature(
            f"mode:topology:{_topo}", "mode", _intent, _title, _summary,
            ("topology", "orchestration", _topo, "default_topology"),
            f"default_topology: {_topo} | /swarm --mode {_topo}",
        )
    )

_CANONICAL_TOPOLOGIES: tuple[tuple[str, str, str, str], ...] = (
    ("solo", "code_ssh_architecture", "Solo", "Direct single-agent execution with full tools and zero delegation hops."),
    ("sequential", "code_ssh_architecture", "Sequential", "Deterministic linear assembly line passing typed artifacts forward."),
    ("parallel", "code_ssh_architecture", "Parallel / fanout_gather", "Concurrent shards or reviewers converging into a gather synthesizer."),
    ("router", "organize_customize", "Router / dispatcher", "Fast front-door intent triage transferring ownership to the best specialist."),
    ("hierarchical", "organize_customize", "Hierarchical / pyramid", "Multi-tier Primary <-> @coordinator <-> @lead <-> workers tree."),
    ("generator_critic", "code_ssh_architecture", "Generator-critic", "Paired maker and blinded verifier/critic iterate until the oracle passes."),
    ("iterative_refinement", "code_ssh_architecture", "Iterative refinement", "Stateful metric-optimization loop: modify, benchmark, parse metric, keep or revert."),
    ("handoff", "code_ssh_architecture", "Handoff (baton pass)", "Peer-to-peer control transfer between specialists with no central bottleneck."),
    ("group_chat", "decide_debate", "Group chat", "Shared multi-specialist room with round-robin or relevance speaker selection."),
    ("magentic", "organize_customize", "Magentic dual-ledger", "Adaptive manager keeping task and progress ledgers and replanning on pushback."),
    ("blackboard", "research_synthesis", "Blackboard", "Event-driven stigmergic coordination through subscribed memory facts."),
    ("hitl", "decide_debate", "Human-in-the-loop", "Declarative human pause, approve and steer checkpoints at risk thresholds."),
)
for _tid, _intent, _title, _summary in _CANONICAL_TOPOLOGIES:
    _add(
        _feature(
            f"mode:v28-topology:{_tid}", "mode", _intent,
            f"Orchestration mode: {_title}", _summary,
            ("topology", "orchestration", "v28", _tid, "mode"),
            f"orchestration_mode: {_tid} | /swarm --mode {_tid}",
        )
    )

for _key, _values, _key_intent in (
    ("qa_gate_mode", ("strict", "adaptive", "advisory"), "code_ssh_architecture"),
    ("isolation_mode", ("auto", "worktree", "shared_claims"), "code_ssh_architecture"),
    ("tier3_overnight_policy", ("queue", "block"), "organize_customize"),
    ("claims_enforce", ("auto", "off", "warn", "refuse"), "code_ssh_architecture"),
    ("sandbox_backend", ("auto", "local", "docker", "ssh", "modal", "daytona", "vercel"), "devops_incidents"),
    ("mascot_motion", ("smooth", "minimal", "reduced", "full", "off"), "organize_customize"),
    ("default_members_density", ("auto", "cards", "matrix", "compact", "expanded"), "organize_customize"),
):
    for _val in _values:
        _add(
            _feature(
                f"mode:{_key}:{_val}", "mode", _key_intent,
                f"{_key}: {_val}",
                f"Configurable {_key.replace('_', ' ')} presentation/policy value '{_val}'.",
                (_key, _val, "mode", "policy"),
                f"{_key}: {_val}",
            )
        )

for _prof in ("auto", "P3", "P5", "P7", "P9", "P12", "P16", "P24", "P32", "P48", "P64", "P128"):
    _add(
        _feature(
            f"profile:{_prof}", "profile", "organize_customize",
            f"Team profile {_prof}",
            ("Elastic team sizing from the goal at launch." if _prof == "auto" else f"Team shape and governance preset {_prof} (a preset, not a role cap)."),
            ("profile", _prof, "team", "preset"),
            f"profile: {_prof}",
        )
    )

# ── workflows: shipped built-ins plus v28 editable YAML recipes ──────────────
_WORKFLOWS: tuple[tuple[str, str, str, str, str], ...] = (
    # (name, intent, status, title, summary)
    ("tdd", "code_ssh_architecture", "stable", "Test-first change", "Write the failing test, make it pass, then clean up; one verifier closes it."),
    ("bugfix-fast", "code_ssh_architecture", "stable", "Bugfix, reproduce first", "Reproduce the defect, apply the smallest fix and verify the regression."),
    ("security-audit", "devops_incidents", "stable", "Threat model, scan, patch, audit", "Threat-model, scan, patch and independently audit the security surface."),
    ("map-reduce", "research_synthesis", "stable", "Parallel shards, one synthesis", "Parallel shards reconciled into one coherent result and verified."),
    ("race-best-of-3", "code_ssh_architecture", "stable", "Best-of-three race", "Three independent candidates, one blinded critic picks the winner."),
    ("research-brief", "research_synthesis", "stable", "Research then brief", "Gather sources, analyse, then write a decision-ready brief."),
    ("ssh-devbox-loop", "code_ssh_architecture", "stable", "SSH devbox loop", "Direct-SSH remote devbox edit, run, verify loop with remote claims."),
    ("debug-bisect", "code_ssh_architecture", "stable", "Debug & bisect", "Reproduce, bisect and isolate a defect before patching."),
    ("perf-bench", "code_ssh_architecture", "stable", "Performance benchmark", "Measure baseline, optimize and verify a numeric performance target."),
    ("codemod", "code_ssh_architecture", "stable", "Codemod", "Mechanical repository-wide refactor with independent verification."),
    ("db-migration", "devops_incidents", "stable", "Database migration", "Plan, stage and verify a reversible database migration."),
    ("fix-ci", "devops_incidents", "stable", "Fix CI", "Reproduce a failing CI job, fix it and prove the pipeline passes."),
    ("sre-incident", "devops_incidents", "stable", "SRE incident response", "Triage a live incident, mitigate and record the post-incident actions."),
    ("council", "decide_debate", "planned", "Council", "Multi-perspective council deliberation with a synthesized verdict."),
    ("delphi", "decide_debate", "planned", "Blind Delphi", "Anonymous multi-round expert elicitation converging on a decision."),
    ("premortem", "decide_debate", "planned", "Pre-mortem", "Assume failure and enumerate the risks and preventions before starting."),
    ("takes", "decide_debate", "planned", "Three takes", "Three independent approaches compared before committing to one."),
    ("crunch", "research_synthesis", "planned", "100-doc crunch", "Crunch a large document corpus into structured evidence and findings."),
    ("interview", "research_synthesis", "planned", "Interview", "Structured user/expert interview synthesis into requirements."),
    ("focus-group", "research_synthesis", "planned", "Focus group", "Simulated multi-segment focus group with synthesized findings."),
    ("multiverse", "decide_debate", "planned", "Multiverse", "Fork alternative strategy universes and compare outcomes."),
    ("dissect", "research_synthesis", "planned", "Dissect", "Decompose a complex artifact or system into an evidence map."),
)
for _wf, _intent, _status, _title, _summary in _WORKFLOWS:
    _add(
        _feature(
            f"workflow:{_wf}", "workflow", _intent, f"Workflow: {_title}", _summary,
            ("workflow", _wf, _title, "yaml", "recipe"),
            (
                f"skills/swarm/workflows/{_wf}.yaml | .swarm/workflows/{_wf}.yaml | hive_scope(action='launch', workflow='{_wf}')"
                if _status == "stable" and _wf in ("ssh-devbox-loop", "debug-bisect", "perf-bench", "codemod", "db-migration", "fix-ci", "sre-incident")
                else f".swarm/workflows/{_wf}.yaml | hive_scope(action='launch', workflow='{_wf}')"
            ),
            status=_status,
        )
    )

# ── .swarm/ tree files and directories ───────────────────────────────────────
_SWARM_FILES: tuple[tuple[str, str, str, str], ...] = (
    # (key, invocation, title, summary)
    ("project.yaml", ".swarm/project.yaml", ".swarm/project.yaml", "Project swarm configuration: interaction_mode, orchestration_mode, routes, remote_ssh and verification posture."),
    ("local.yaml", ".swarm/local.yaml", ".swarm/local.yaml", "Gitignored personal project overrides."),
    ("PINNED.md", ".swarm/PINNED.md", ".swarm/PINNED.md", "Project constitution: durable rules, taste and hard constraints."),
    ("config.yaml", "$HERMES_HOME/swarm/config.yaml", "Global swarm config", "Global user defaults inherited by every project and space."),
    ("taste.md", "$HERMES_HOME/swarm/taste.md", "Global taste.md", "Global style and quality defaults inherited by every project."),
    ("roles/", ".swarm/roles/*.md", ".swarm/roles/", "Editable custom role personas and bindings."),
    ("workflows/", ".swarm/workflows/*.yaml", ".swarm/workflows/", "Editable workflow recipes; a repo file overrides a built-in template."),
    ("rubrics/", ".swarm/rubrics/*.md", ".swarm/rubrics/", "Anti-slop and voice rubrics used by verification."),
    ("templates/", ".swarm/templates/*.md", ".swarm/templates/", "Reusable document and artifact templates."),
    ("wiki/", ".swarm/wiki/", ".swarm/wiki/", "Compiled institutional memory pages (INDEX, MAP, LANDMINES, DECISIONS, GLOSSARY, ENTITIES, LESSONS)."),
    ("tools/", ".swarm/tools/", ".swarm/tools/", "Quarantined project-specific helper tools awaiting owner approval."),
    ("outbox/", ".swarm/outbox/", ".swarm/outbox/", "Staged Tier-3 external actions awaiting human approval."),
    ("brain/", ".swarm/brain/", ".swarm/brain/", "Three-tier file-backed cognitive brain root."),
    ("packs/", "$HERMES_HOME/swarm/packs/", "Global packs", "Portable .swarmpack bundles and global pack library."),
    ("NORTH_STAR.md", ".swarm/brain/NORTH_STAR.md", "NORTH_STAR.md", "Single-writer project vision anchor."),
    ("PLAN.json", ".swarm/brain/PLAN.json", "PLAN.json", "Structured milestone and requirement ledger."),
    ("FOCUS.md", ".swarm/brain/FOCUS.md", "FOCUS.md", "Current milestone focus and horizon."),
    ("HANDOVER.md", ".swarm/brain/HANDOVER.md", "HANDOVER.md", "Cross-shift handover log with dead ends and next priority."),
    ("ledger.json", ".swarm/brain/ledger.json", "ledger.json", "Machine-readable brain ledger."),
    ("INDEX.md", ".swarm/wiki/INDEX.md", "Wiki INDEX.md", "Institutional wiki entry point."),
    ("MAP.md", ".swarm/wiki/MAP.md", "Wiki MAP.md", "Map of repository subsystems and owners."),
    ("LANDMINES.md", ".swarm/wiki/LANDMINES.md", "Wiki LANDMINES.md", "Known traps and ruled-out approaches."),
    ("DECISIONS.md", ".swarm/wiki/DECISIONS.md", "Wiki DECISIONS.md", "Prior decisions checked for contradictions."),
    ("GLOSSARY.md", ".swarm/wiki/GLOSSARY.md", "Wiki GLOSSARY.md", "Project vocabulary and identifier canonicalization."),
    ("ENTITIES.md", ".swarm/wiki/ENTITIES.md", "Wiki ENTITIES.md", "Key entities and their relationships."),
    ("LESSONS.md", ".swarm/wiki/LESSONS.md", "Wiki LESSONS.md", "Accumulated verified lessons."),
)
for _key, _inv, _title, _summary in _SWARM_FILES:
    _add(
        _feature(
            f"file:{_key}", "file", "organize_customize", _title, _summary,
            ("swarm", "file", "config", _key, _inv),
            _inv,
        )
    )

# ── slash commands, tools and skills ─────────────────────────────────────────
_COMMANDS: tuple[tuple[str, str, str, str, str], ...] = (
    # (id/token, intent, status, title, summary)
    ("swarm", "organize_customize", "stable", "/swarm <goal>", "Start a swarm for a goal in this chat; /swarm status | pause | resume | stop."),
    ("swarm-status", "organize_customize", "stable", "/swarm-status", "Long spelling of /swarm status; accepts a swarm id."),
    ("swarm-goal", "research_synthesis", "stable", "/swarm-goal", "Open a long-running multi-stage campaign for a goal."),
    ("swarm-pause", "organize_customize", "stable", "/swarm-pause", "Pause the active campaign after the current step."),
    ("swarm-resume", "organize_customize", "stable", "/swarm-resume", "Resume a paused campaign."),
    ("swarm-replay", "organize_customize", "stable", "/swarm-replay", "Replay swarm state at a sequence number."),
    ("status", "organize_customize", "stable", "/swarm status", "Show where the swarm is and what needs the human."),
    ("history", "organize_customize", "stable", "/swarm history", "List past swarms in this repo and inspect archives."),
    ("stop", "organize_customize", "stable", "/swarm stop", "End the swarm here and show what changed."),
    ("pause", "organize_customize", "stable", "/swarm pause", "Give normal tools back and suspend the swarm."),
    ("resume", "organize_customize", "stable", "/swarm resume", "Resume a suspended swarm."),
    ("undo", "code_ssh_architecture", "stable", "/swarm undo", "Revert only this swarm's landed commits."),
    ("harvest", "code_ssh_architecture", "stable", "/swarm harvest", "Land verified lanes now, including partial workstream harvest."),
    ("export", "organize_customize", "stable", "/swarm export", "Write a portable proof capsule for the completed swarm."),
    ("import", "organize_customize", "stable", "/swarm import", "Rebuild a swarm from a snapshot."),
    ("help", "organize_customize", "stable", "/swarm help", "Categorized master help table and capability explorer."),
    ("reply", "decide_debate", "stable", "/swarm reply", "Answer a needs_you question in chat; the lane resumes."),
    ("approve", "decide_debate", "stable", "/swarm approve", "Approve a staged Tier-3 outbox action."),
    ("reject", "decide_debate", "stable", "/swarm reject", "Reject a staged Tier-3 outbox action."),
    ("fork", "organize_customize", "stable", "/swarm fork", "Branch a new swarm from this one or an earlier sequence."),
    ("nudge", "organize_customize", "stable", "/swarm nudge", "Wake one lane and hand it a steer."),
    ("retire", "organize_customize", "stable", "/swarm retire", "Stand one teammate down."),
    ("pin", "organize_customize", "stable", "/swarm pin", "Keep a swarm in history so pruning never removes it."),
    ("pod", "organize_customize", "stable", "/swarm pod pause|resume|steer|list", "Hold or re-aim one pod."),
    ("space", "organize_customize", "stable", "/swarm space", "List, save, attach or detach Topic Spaces and Named Spaces."),
    ("say", "organize_customize", "stable", "/swarm say @<agent|all> <msg>", "Room-mode direct group steering to one agent or all."),
    ("suggest", "organize_customize", "stable", "/swarm suggest", "Five tailored commands for the current chat and folder."),
    ("init", "organize_customize", "stable", "/swarm init", "Interactive .swarm/ setup via ask_choice."),
    ("save-workflow", "organize_customize", "stable", "/swarm save-workflow <name>", "Export the current run to .swarm/workflows/<name>.yaml."),
    ("learn-voice", "write_document_craft", "stable", "/swarm learn-voice <paths>", "Distill a voice/style guide from sample documents into .swarm/."),
    ("split", "code_ssh_architecture", "stable", "/swarm split <goal>", "Partition a goal into disjoint parallel workstream lanes."),
    ("watch-pr", "code_ssh_architecture", "stable", "/swarm watch-pr", "Read-only PR CI/conflict/review triage report via gh CLI."),
    ("onboard", "organize_customize", "stable", "/swarm onboard", "Probe the workspace and scaffold initial .swarm/ map and context."),
    ("import-memory", "organize_customize", "stable", "/swarm import-memory", "Import durable facts and notes into the active Space or .swarm/ store."),
    ("budget", "organize_customize", "stable", "/swarm budget | hive_scope(action='budget')", "Inspect scope token, uncached, cost, and limit status (0 = unlimited)."),
    ("set-limits", "organize_customize", "stable", "/swarm limits | hive_scope(action='set_limits')", "Raise, set, or clear scope limits live (clear_all=true for unlimited)."),
    ("unfreeze", "organize_customize", "stable", "/swarm unfreeze | hive_scope(action='unfreeze')", "Clear a budget freeze, raise/remove caps, and optionally resume workers."),
    ("config", "organize_customize", "stable", "/swarm config | hive_scope(action='config')", "Read, override, or reset runtime plugin config live under plugin-data/."),
    ("inspect", "organize_customize", "stable", "hive_scope(action='inspect')", "Full live diagnostics: budget, limits, claims, steps, members, freeze state."),
    ("step-control", "organize_customize", "stable", "/swarm skip | hive_scope(action='step_control')", "Skip, cancel, reset, retry, pause, or resume any step including placeholders."),
    ("member-control", "organize_customize", "stable", "hive_scope(action='member_control')", "Pause, resume, retire, or nudge any teammate directly."),
    ("dry-run", "organize_customize", "stable", "/swarm dry-run <goal>", "Two-second zero-token preview of cast, orchestration mode, rubric and spend."),
    ("why", "organize_customize", "stable", "/swarm why", "Explain the current swarm state and decisions."),
)
for _cmd, _intent, _status, _title, _summary in _COMMANDS:
    _add(
        _feature(
            f"command:{_cmd}", "command", _intent, _title, _summary,
            ("command", "slash", _cmd, _title.lstrip("/")),
            _title,
            status=_status,
        )
    )

_TOOLS: tuple[tuple[str, str, str], ...] = (
    ("hive_scope", "organize_customize", "Open, launch, inspect, resize, fork, integrate, close, approve and query swarm capabilities."),
    ("hive_spawn", "organize_customize", "Spawn @coordinator, leads, specialists and helpers into a scope."),
    ("hive_post", "organize_customize", "Post coordination messages, steer roadside feedback and ask decisions."),
    ("hive_inbox", "organize_customize", "Read unread messages and wake notices for a teammate."),
    ("hive_submit", "code_ssh_architecture", "Submit a lane result with evidence, verdict or handoff."),
    ("hive_memory", "research_synthesis", "Store and retrieve facts, decisions and shared workspace context."),
    ("hive_artifact", "write_document_craft", "Attach reports, diffs, tables, slides and other artifacts to the board."),
    ("hive_task", "code_ssh_architecture", "Plan, claim, lease, reparent, requeue and complete DAG steps."),
    ("hive_review", "decide_debate", "Record independent reviews, vetoes and verdict contributions."),
)
for _tool, _intent, _summary in _TOOLS:
    _add(
        _feature(
            f"tool:{_tool}", "tool", _intent, _tool, _summary,
            ("tool", "hive", _tool, "coordination"),
            f"{_tool}(...)",
        )
    )
_add(
    _feature(
        "tool:hive_scope:capabilities", "tool", "organize_customize",
        "Capability lookup (hive_scope action='capabilities')",
        "Sub-5ms lookup across the feature catalog by intent, query or kind.",
        ("capabilities", "catalog", "lookup", "intent", "query", "suggestions"),
        "hive_scope(action='capabilities', intent=..., query=...)",
    ),
    _feature(
        "skill:swarm", "skill", "organize_customize",
        "Swarm skill", "Primary and teammate operating contract for Vision-Only Primary and @coordinator teams.",
        ("skill", "swarm", "primary", "coordinator", "operating"),
        "skill_view('hermes-swarm:swarm')",
    ),
    _feature(
        "skill:swarm-cooperation", "skill", "organize_customize",
        "Swarm cooperation skill", "Coordination playbook for @coordinator, helper roles, disjoint claims and verified QA.",
        ("skill", "cooperation", "coordinator", "helper", "claims", "qa"),
        "skill_view('hermes-swarm:swarm-cooperation')",
    ),
)

# ── domain packs ─────────────────────────────────────────────────────────────
_DOMAIN_PACKS: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
    ("software", "code_ssh_architecture", "Software Engineering", ("code", "bug", "api", "backend", "frontend", "react", "python", "typescript", "test", "cli", "repo", "refactor", "database")),
    ("science.lit", "research_synthesis", "Scientific Research & Literature", ("paper", "literature", "doi", "pubmed", "arxiv", "citation", "clinical", "study", "hypothesis", "experiment", "scientific", "meta-analysis")),
    ("quant.ml", "research_synthesis", "Quant Finance & ML", ("quant", "sharpe", "backtest", "alpha", "portfolio", "trading", "ml", "training", "dataset", "eval", "feature", "benchmark")),
    ("legal.compliance", "decide_debate", "Legal & Compliance", ("contract", "legal", "compliance", "gdpr", "hipaa", "sec", "clause", "liability", "redline", "policy", "audit", "privacy")),
    ("strategy.product", "research_synthesis", "Product Strategy & Intel", ("strategy", "prd", "roadmap", "pricing", "competitor", "market", "positioning", "gtm", "launch", "product")),
    ("creative.studio", "write_document_craft", "Creative, Media & Document Studio", ("creative", "game", "storyboard", "scene", "asset", "narrative", "design", "visual", "studio", "docx", "xlsx", "pptx", "office", "prose", "redline", "spreadsheet", "slides", "docs", "report")),
    ("ops.sre", "devops_incidents", "Ops, SRE & SecOps", ("ops", "sre", "incident", "oncall", "runbook", "monitoring", "alert", "latency", "outage", "security")),
    ("edu.curriculum", "research_synthesis", "Education & Curriculum", ("education", "curriculum", "lesson", "course", "syllabus", "learner", "teaching", "assessment")),
    ("l10n.global", "write_document_craft", "Global Localization", ("localization", "translation", "locale", "i18n", "l10n", "rtl", "language", "terminology")),
    ("hw.engineering", "code_ssh_architecture", "Hardware & Engineering", ("hardware", "pcb", "circuit", "firmware", "mechanical", "cad", "embedded", "datasheet", "sensor")),
    ("exec.cos", "organize_customize", "Executive Chief-of-Staff", ("executive", "chief", "staff", "briefing", "calendar", "memo", "strategy", "operations", "cos")),
)
for _pack, _intent, _label, _keywords in _DOMAIN_PACKS:
    _add(
        _feature(
            f"domain_pack:{_pack}", "domain_pack", _intent,
            f"Domain pack: {_label}", f"{_label} domain pack with roles, artifact schemas, oracles and workstreams.",
            ("domain", "pack", "domain_pack", _pack, _label.lower(), *_keywords),
            f"domain_pack: {_pack}",
        )
    )

# ── shipped .swarmpack bundles (packs/*.swarmpack) ───────────────────────────
_SHIPPED_SWARMPACKS: tuple[tuple[str, str, str, str], ...] = (
    ("academic-lit-review", "research_synthesis", "Academic literature review pack", "Bundled .swarmpack for structured literature review and synthesis."),
    ("bilingual-ar-en-studio", "write_document_craft", "Bilingual AR/EN studio pack", "Bundled .swarmpack for Arabic/English translation, RTL and localization."),
    ("contract-redliner", "decide_debate", "Contract redliner pack", "Bundled .swarmpack for legal clause review, redlining and compliance checks."),
    ("council-advisor", "decide_debate", "Council advisor pack", "Bundled .swarmpack for multi-perspective executive council deliberation."),
    ("delphi-forecaster", "decide_debate", "Delphi forecaster pack", "Bundled .swarmpack for blinded multi-round forecasting and consensus."),
    ("folder-declutterer", "organize_customize", "Folder declutterer pack", "Bundled .swarmpack for safe file organization and workspace cleanup."),
    ("longform-writers-room", "write_document_craft", "Longform writers room pack", "Bundled .swarmpack for editorial planning, drafting and copy editing."),
    ("market-competitor-dossier", "research_synthesis", "Market & competitor dossier pack", "Bundled .swarmpack for competitive intelligence and market dossiers."),
    ("spreadsheet-document-studio", "write_document_craft", "Spreadsheet & document studio pack", "Bundled .swarmpack for Office docs, spreadsheets and slide decks."),
    ("sre-incident-warroom", "devops_incidents", "SRE incident war room pack", "Bundled .swarmpack for incident triage, mitigation and postmortems."),
    ("ssh-gpu-perf-lab", "code_ssh_architecture", "SSH GPU perf lab pack", "Bundled .swarmpack for remote SSH GPU benchmarking and optimization."),
    ("strict-tdd-engineering", "code_ssh_architecture", "Strict TDD engineering pack", "Bundled .swarmpack for red-first TDD engineering and verification."),
)
for _sp_slug, _sp_intent, _sp_title, _sp_summary in _SHIPPED_SWARMPACKS:
    _add(
        _feature(
            f"swarmpack:{_sp_slug}", "swarmpack", _sp_intent, _sp_title, _sp_summary,
            ("swarmpack", "pack", _sp_slug, "bundle"),
            f"packs/{_sp_slug}.swarmpack",
            status="stable",
        )
    )


# ── derived indexes (built once; lookup is pure dict/list work) ──────────────
FEATURE_CATALOG: dict[str, tuple[dict[str, Any], ...]] = {
    intent_id: tuple(entry for entry in _FEATURES if entry["intent"] == intent_id)
    for intent_id in INTENT_IDS
}
ALL_FEATURES: tuple[dict[str, Any], ...] = tuple(_FEATURES)
FEATURES = ALL_FEATURES
FEATURE_INDEX: dict[str, dict[str, Any]] = {entry["id"]: entry for entry in ALL_FEATURES}

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_INTENT_ALIASES: dict[str, str] = {}
for _intent in INTENTS:
    _id = _intent["id"]
    _label = _intent["label"].lower()
    aliases = {
        _id,
        _id.replace("_", " "),
        _label,
        _label.replace("&", "and").replace("/", " "),
        _id.split("_")[0],
        " ".join(_TOKEN_RE.findall(_label)[:1]),
    }
    for _alias in aliases:
        _clean = " ".join(_TOKEN_RE.findall(_alias.lower()))
        if _clean:
            _INTENT_ALIASES[_clean] = _id


def _intent_key(raw: Any) -> str:
    text = str(raw or "").strip().lower()
    if not text or text in ("all", "*", "any"):
        return ""
    clean = " ".join(_TOKEN_RE.findall(text))
    if clean in _INTENT_ALIASES:
        return _INTENT_ALIASES[clean]
    for alias, intent_id in _INTENT_ALIASES.items():
        if clean.startswith(alias) or alias.startswith(clean):
            return intent_id
    return ""


def _entry_public(entry: Mapping[str, Any]) -> dict[str, Any]:
    out = dict(entry)
    out["keywords"] = list(entry.get("keywords") or ())
    out["intent_label"] = INTENT_LABELS.get(str(entry.get("intent") or ""), "")
    return out


def _haystack(entry: Mapping[str, Any]) -> str:
    return " ".join(
        (
            str(entry.get("id") or ""),
            str(entry.get("title") or ""),
            str(entry.get("summary") or ""),
            str(entry.get("invocation") or ""),
            str(entry.get("kind") or ""),
            str(entry.get("intent") or ""),
            " ".join(entry.get("keywords") or ()),
        )
    ).lower()


_HAYSTACKS: dict[str, str] = {entry["id"]: _haystack(entry) for entry in ALL_FEATURES}
_KEYWORDSETS: dict[str, frozenset[str]] = {
    entry["id"]: frozenset(entry.get("keywords") or ()) for entry in ALL_FEATURES
}


def all_features() -> list[dict[str, Any]]:
    """Every catalog entry as JSON-friendly dicts (defensive copy)."""
    return [_entry_public(entry) for entry in ALL_FEATURES]


def get_feature(feature_id: str) -> dict[str, Any] | None:
    entry = FEATURE_INDEX.get(str(feature_id or "").strip())
    return _entry_public(entry) if entry else None


def features_for_intent(intent: str, *, kind: str = "") -> list[dict[str, Any]]:
    iid = _intent_key(intent)
    if not iid:
        return []
    kind_clean = str(kind or "").strip().lower()
    return [
        _entry_public(entry)
        for entry in FEATURE_CATALOG.get(iid, ())
        if not kind_clean or entry["kind"] == kind_clean
    ]


def lookup(intent: str = "", query: str = "", kind: str = "", limit: int = 0) -> dict[str, Any]:
    """Filter/rank the catalog by intent, free-text query and kind (pure, <5 ms)."""
    raw_intent = str(intent or "").strip()
    iid = _intent_key(raw_intent)
    kind_clean = str(kind or "").strip().lower()
    query_clean = str(query or "").strip()
    tokens = _TOKEN_RE.findall(query_clean.lower())

    if raw_intent and not iid and raw_intent.lower() not in ("all", "*", "any"):
        return {
            "intent": "",
            "intent_label": "",
            "query": query_clean,
            "kind": kind_clean,
            "features": [],
            "count": 0,
            "total_matches": 0,
            "unknown_intent": raw_intent,
            "intents": [dict(item) for item in INTENTS],
            "catalog_version": CATALOG_VERSION,
        }

    candidates = FEATURE_CATALOG.get(iid, ALL_FEATURES) if iid else ALL_FEATURES
    if kind_clean:
        candidates = tuple(entry for entry in candidates if entry["kind"] == kind_clean)

    scored: list[tuple[int, str, dict[str, Any]]] = []
    if not tokens:
        for entry in candidates:
            scored.append((0, entry["id"], entry))
        scored.sort(key=lambda row: row[1])
    else:
        q_low = query_clean.lower()
        for entry in candidates:
            eid = entry["id"]
            hay = _HAYSTACKS.get(eid, "")
            kw = _KEYWORDSETS.get(eid, frozenset())
            score = 0
            matched_tokens = 0
            for tok in tokens:
                tok_score = 0
                if tok in kw:
                    tok_score += 6
                if tok in entry["title"].lower():
                    tok_score += 4
                if tok in eid.lower():
                    tok_score += 3
                if tok in entry["invocation"].lower():
                    tok_score += 2
                if tok in hay:
                    tok_score += 1
                if tok_score:
                    matched_tokens += 1
                    score += tok_score
            if matched_tokens == 0:
                continue
            # Prefer full-token matches via strong bonus; keep partial matches ranked below them
            # instead of silently returning 0 hits on 2-3 word natural queries.
            if matched_tokens == len(tokens):
                score += 20
            score += matched_tokens * 2
            if q_low == eid.lower() or q_low == entry["title"].lower():
                score += 100
            elif q_low in entry["title"].lower():
                score += 12
            elif q_low in hay:
                score += 6
            scored.append((score, eid, entry))
        scored.sort(key=lambda row: (-row[0], row[1]))

    total = len(scored)
    if limit and int(limit) > 0:
        scored = scored[: int(limit)]

    return {
        "intent": iid,
        "intent_label": INTENT_LABELS.get(iid, "") if iid else "",
        "query": query_clean,
        "kind": kind_clean,
        "features": [_entry_public(entry) for _, _, entry in scored],
        "count": len(scored),
        "total_matches": total,
        "intents": [dict(item) for item in INTENTS],
        "catalog_version": CATALOG_VERSION,
    }


def search(query: str = "", *, intent: str = "", kind: str = "", limit: int = 0) -> dict[str, Any]:
    """Alias for :func:`lookup` with the query as the first positional argument."""
    return lookup(intent=intent, query=query, kind=kind, limit=limit)


# ── proactive concierge pitches (Primary 2-3 option discount) ────────────────
_PITCH_CUES = frozenset(
    {
        "help", "suggest", "suggestion", "suggestions", "idea", "ideas", "plan", "options",
        "option", "choose", "decide", "which", "how", "what", "where", "start", "build",
        "create", "design", "research", "compare", "organize", "improve", "review", "?",
    }
)
_PITCH_FALLBACKS = ("workflow:tdd", "workflow:research-brief", "workflow:council")


def _normalize_pitch_mode(mode: Any) -> str:
    text = str(mode or "").strip().lower()
    return text if text in ("smart", "frequent", "off") else "off"


def _smart_should_pitch(text: str) -> bool:
    clean = text.strip()
    if not clean:
        return False
    words = clean.lower().split()
    if len(words) <= 4:
        return True
    low = clean.lower()
    if "?" in clean:
        return True
    return any(cue in words for cue in _PITCH_CUES)


def primary_pitch(
    user_message: str = "",
    *,
    mode: str = "off",
    limit: int = 3,
    intent: str = "",
) -> dict[str, Any]:
    """Return the governed 2-3 option pitch for Primary (``off`` = no pitch).

    ``smart`` pitches only for open-ended/ambiguous requests; ``frequent`` pitches
    whenever there is a message; ``off`` never pitches.  Options are drawn from
    the same catalog the ``capabilities`` action serves.
    """
    mode_clean = _normalize_pitch_mode(mode)
    if mode_clean == "off":
        return {"mode": mode_clean, "should_pitch": False, "options": [], "reason": "proactive_suggestions_off"}
    text = str(user_message or "").strip()
    if not text:
        return {"mode": mode_clean, "should_pitch": False, "options": [], "reason": "empty_message"}
    if text.lower().startswith("/swarm"):
        return {"mode": mode_clean, "should_pitch": False, "options": [], "reason": "explicit_swarm_command"}
    if mode_clean == "smart" and not _smart_should_pitch(text):
        return {"mode": mode_clean, "should_pitch": False, "options": [], "reason": "concrete_request"}

    pitch_limit = max(2, min(3, int(limit or 3)))
    found = lookup(intent=intent, query=text, limit=pitch_limit * 3)["features"]
    picked: list[dict[str, Any]] = []
    seen: set[str] = set()
    for feature in found:
        if feature["id"] in seen:
            continue
        seen.add(feature["id"])
        picked.append(
            {
                "id": feature["id"],
                "kind": feature["kind"],
                "intent": feature["intent"],
                "title": feature["title"],
                "invocation": feature["invocation"],
                "summary": feature["summary"],
            }
        )
        if len(picked) >= pitch_limit:
            break
    if len(picked) < 2:
        for fid in _PITCH_FALLBACKS:
            entry = FEATURE_INDEX.get(fid)
            if entry is None or fid in seen:
                continue
            seen.add(fid)
            picked.append(
                {
                    "id": fid,
                    "kind": entry["kind"],
                    "intent": entry["intent"],
                    "title": entry["title"],
                    "invocation": entry["invocation"],
                    "summary": entry["summary"],
                }
            )
            if len(picked) >= pitch_limit:
                break
    return {
        "mode": mode_clean,
        "should_pitch": bool(picked),
        "options": picked,
        "reason": "open_ended" if mode_clean == "smart" else "frequent",
    }


def catalog_stats() -> dict[str, Any]:
    by_intent = {iid: len(FEATURE_CATALOG.get(iid, ())) for iid in INTENT_IDS}
    by_kind: dict[str, int] = {}
    by_status: dict[str, int] = {}
    for entry in ALL_FEATURES:
        by_kind[entry["kind"]] = by_kind.get(entry["kind"], 0) + 1
        by_status[entry["status"]] = by_status.get(entry["status"], 0) + 1
    return {
        "catalog_version": CATALOG_VERSION,
        "total": len(ALL_FEATURES),
        "intents": by_intent,
        "kinds": by_kind,
        "statuses": by_status,
    }


def validate_catalog() -> dict[str, Any]:
    """Structural self-check used by CI (six intents, unique ids, complete rows)."""
    errors: list[str] = []
    if len(INTENTS) != 6:
        errors.append(f"expected 6 intents, found {len(INTENTS)}")
    labels = {item["label"] for item in INTENTS}
    if len(labels) != len(INTENTS):
        errors.append("intent labels are not unique")
    seen_ids: set[str] = set()
    for iid in INTENT_IDS:
        if not FEATURE_CATALOG.get(iid):
            errors.append(f"intent {iid!r} has no features")
    for entry in ALL_FEATURES:
        eid = str(entry.get("id") or "")
        if not eid:
            errors.append("feature with empty id")
            continue
        if eid in seen_ids:
            errors.append(f"duplicate feature id {eid!r}")
        seen_ids.add(eid)
        if entry.get("intent") not in INTENT_LABELS:
            errors.append(f"feature {eid!r} has unknown intent {entry.get('intent')!r}")
        for field in ("kind", "title", "summary", "invocation"):
            if not str(entry.get(field) or "").strip():
                errors.append(f"feature {eid!r} missing {field}")
        if not entry.get("keywords"):
            errors.append(f"feature {eid!r} missing keywords")
    return {"ok": not errors, "errors": errors, "stats": catalog_stats()}


__all__ = [
    "ALL_FEATURES",
    "CATALOG_VERSION",
    "FEATURES",
    "FEATURE_CATALOG",
    "FEATURE_INDEX",
    "INTENTS",
    "INTENT_IDS",
    "INTENT_LABELS",
    "all_features",
    "catalog_stats",
    "features_for_intent",
    "get_feature",
    "lookup",
    "primary_pitch",
    "search",
    "validate_catalog",
]
