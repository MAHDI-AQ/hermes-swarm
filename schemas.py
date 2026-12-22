"""Tool schemas for hermes-swarm — 9 orthogonal hive_* tools across 3 toolsets.

Cold-chat token diet: every tool, action, and property is preserved.
Property descriptions survive only where the name alone is ambiguous (enum semantics,
defaults, or nested shapes); tool descriptions stay one short clause each because they are
the model's only tool-selection signal in a cold, non-swarm chat.
"""

from __future__ import annotations

import json

TOOLSET_LEAF = "swarm-leaf"
TOOLSET_COLLAB = "swarm-collab"
TOOLSET_MANAGE = "swarm-manage"


def _s() -> dict:
    """Fresh ``{"type": "string"}``; sharing one dict would alias across properties."""
    return {"type": "string"}


def _i() -> dict:
    return {"type": "integer"}


def _b() -> dict:
    return {"type": "boolean"}


def _o() -> dict:
    return {"type": "object"}


def _arr() -> dict:
    """Fresh ``array``; element types are named by the property (paths, files, targets…)."""
    return {"type": "array"}


_ATTACHMENT_ITEMS = {
    "anyOf": [
        {"type": "string"},
        {"type": "integer"},
        {"type": "object"},
    ]
}

_ATTACHMENTS_PROP = {
    "type": "array",
    "items": _ATTACHMENT_ITEMS,
    "description": "Paths/IDs/{path,kind,name}.",
}

_REVIEW_VERDICT_PROPS = {
    "verdict_data": {"type": "object", "description": "{target,status,falsifier,gaps,advisories=non-blocking nits on PASS}."},
    "checks": {"type": "array", "description": "{cmd,exit_code,output_summary}."},
    "artifacts_produced": _arr(),
    "structured_output": {"type": "object"},
}

_STRUCTURED_VERDICT_PROPS = {
    **_REVIEW_VERDICT_PROPS,
    "contract_schema": {"type": "object"},
    "required_fields": _arr(),
}


HIVE_SUBMIT = {
    "name": "hive_submit",
    "description": (
        "Finish step (done/blocked; judges: pass/fail/needs_info/blocked). "
        "Also accepts: files, evidence, artifacts, facts, checklist_completed, handoff, partial, blocker."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "outcome": {
                "type": "string",
                "enum": ["done", "pass", "fail", "blocked", "needs_info"],
            },
            "step_id": {"type": "integer"},
            "summary": _s(),
            "target": _s(),
            "targets": _arr(),
            "files": _arr(),
            "evidence": {"type": "array", "description": "Real cmd/path, not 'ok'."},
            "artifacts": {"type": "array", "description": "{name,kind,text}|path."},
            "checklist_completed": {"type": "array", "description": "Done IDs."},
            "handoff": _o(),
            "resolved_falsifiers": {"type": "array", "description": "Fixed falsifiers."},
            "attachments": _ATTACHMENTS_PROP,
            "claims": {"type": "array", "description": "{text,source}."},
            "facts": {
                "type": "array",
                "description": "Facts [{key,value,kind?,namespace?}] (<=64).",
                "items": {
                    "type": "object",
                    "properties": {
                        "key": _s(),
                        "value": {},
                        "kind": _s(),
                        "namespace": _s(),
                    },
                    "required": ["key", "value"],
                },
            },
            **_STRUCTURED_VERDICT_PROPS,
        },
        "required": [],
    },
}

HIVE_POST = {
    "name": "hive_post",
    "description": (
        "Post message/decision (@name,@all,human). kind='need_decision'/decision=true escalates; resolves closes."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "to": {"type": "string", "description": "'@name','@parent','@all','human'."},
            "message": _s(),
            "kind": {
                "type": "string",
                "enum": ["info", "need_decision", "verdict", "steer"],
            },
            "attachments": _ATTACHMENTS_PROP,
            "reply_to": {"type": "integer"},
            "thread_id": _s(),
            "channel": _s(),
            "urgency": {"type": "string", "enum": ["normal", "high", "blocking"]},
            "pin": _b(),
            "decision": _b(),
            "resolves": {"type": "integer"},
            "grant_paths": {"type": "array", "description": "Widen 1 live writable teammate's paths mid-flight (kind='steer', owner/coord, no decision/resolves)."},
        },
    },
}

HIVE_INBOX = {
    "name": "hive_inbox",
    "description": (
        "Read board messages since last seq; filter or advance=false to peek."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "since_seq": {"type": "integer"},
            "before_seq": {"type": "integer"},
            "limit": {"type": "integer"},
            "channel": _s(),
            "thread_id": _s(),
            "pinned_only": _b(),
            "kinds": {"type": "array"},
            "from_member": _s(),
            "max_chars": {"type": "integer"},
            "compact": _b(),
            "advance": _b(),
        },
    },
}

HIVE_MEMORY = {
    "name": "hive_memory",
    "description": "Shared facts: put(key,value,kind), query, verify, dispute, retract.",
    "parameters": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": [
                    "query", "put", "verify", "dispute", "retract",
                    "list", "get", "read", "search", "set", "add", "store", "write", "delete", "remove",
                ],
            },
            "key": _s(),
            "value": {"description": "Value."},
            "kind": {
                "type": "string",
                "enum": ["env", "port", "schema", "contract", "cmd", "decision", "artifact", "convention", "fact"],
            },
            "namespace": _s(),
            "confidence": {"type": "number", "minimum": 0.0, "maximum": 1.0},
            "min_confidence": {"type": "number"},
            "evidence_ref": _s(),
            "project_key": _s(),
            "fact_id": {"type": "integer"},
            "verdict": {"type": "string", "enum": ["confirmed", "disputed"]},
            "reason": _s(),
            "since_id": _i(),
            "query": _s(),
            "max_tokens": _i(),
            "limit": _i(),
        },
    },
}

HIVE_ARTIFACT = {
    "name": "hive_artifact",
    "description": "Artifacts: publish/list/fetch/slice(start_line,end_line)/annotate.",
    "parameters": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["publish", "list", "fetch", "get", "slice", "annotate"],
            },
            "scope_id": _s(),
            "kind": {
                "type": "string",
                "enum": ["diff", "screenshot", "image", "visual_diff", "report", "table", "log", "file", "data"],
            },
            "name": _s(),
            "uri": _s(),
            "version": {"type": "integer"},
            "path": _s(),
            "content": _s(),
            "artifact_id": {"type": "integer"},
            "start_line": _i(),
            "end_line": _i(),
            "line_start": _i(),
            "line_end": _i(),
            "annotations_limit": _i(),
            "severity": {"type": "string", "enum": ["blocker", "nit"]},
            "anchor": _s(),
            "body": _s(),
            "max_chars": _i(),
            "limit": _i(),
        },
        "required": ["action"],
    },
}

_STEP_ITEM_PROPS = {
    "name": _s(),
    "objective": _s(),
    "role": _s(),
    "persona": _s(),
    "paths": _arr(),
    "spec_sections": _arr(),
    "depends_on": _arr(),
    "depends_on_indices": _arr(),
    "evidence_cmd": _s(),
    "workstream": _s(),
    "read_only": _b(),
    "acceptance_cmd": _s(),
    "contract_schema": _o(),
    "required_fields": _arr(),
}

_STEP_ITEM_SCHEMA = {"type": "object", "properties": _STEP_ITEM_PROPS, "required": ["name", "objective"]}

HIVE_TASK = {
    "name": "hive_task",
    "description": (
        "DAG/tasks: claim/split/plan_steps/reparent/skip/requeue/cancel/lease/checkpoint/adopt_winner/pause_step/resume_step. "
        "Also accepts: request_helper,helper,brief,paths,workstream,acceptance_cmd,evidence_cmd,objective,read_only."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": [
                    "dag", "claim", "split", "plan_steps", "request_helper", "cancel", "reparent",
                    "skip", "requeue", "lease", "checkpoint", "adopt_winner",
                    "pause_step", "resume_step",
                ],
            },
            "filter": {"type": "string", "enum": ["ready", "mine", "all"]},
            "task": _s(),
            "step_id": {"type": "integer", "minimum": 1},
            "role": _s(),
            "helper": {"type": "string", "enum": ["toolsmith", "briefer", "chore"]},
            "brief": _s(),
            "paths": _arr(),
            "subtasks": {"type": "array", "items": _STEP_ITEM_SCHEMA},
            "steps": {"type": "array", "description": "Alias of subtasks."},
            "depends_on": _arr(),
            "reason": _s(),
            "op": {
                "type": "string",
                "enum": ["renew", "release", "transfer", "history", "wait_status", "wait_cancel"],
            },
            "all": _b(),
            "to": _s(),
            "ttl_s": {"type": "integer", "minimum": 30},
            "wait_on_conflict": _b(),
            "wait_timeout_s": {"type": "integer", "minimum": 5, "maximum": 1800},
            "summary": _s(),
            "files": _arr(),
            "edges": {"type": "array"},
            "subscribe_facts": _arr(),
            "race_group": _s(),
            "winner_step_id": {"type": "integer"},
            "limit": _i(),
        },
        "required": ["action"],
    },
}

HIVE_REVIEW = {
    "name": "hive_review",
    "description": "Peer reviews: open/critique/commit/vote/resolve/status.",
    "parameters": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["open", "critique", "commit", "vote", "resolve", "status"]},
            "review_id": {"type": "integer"},
            "artifact_ref": _s(),
            "reviewers": _arr(),
            "rubric": _arr(),
            "quorum_mode": {
                "type": "string",
                "enum": ["majority", "super", "supermajority", "unanimous"],
                "description": "super/supermajority=2/3.",
            },
            "min_votes": _i(),
            "blind": _b(),
            "ab_swap": _b(),
            "max_rounds": _i(),
            "decision": {"type": "string", "enum": ["approve", "request_changes", "abstain"]},
            "severity": {"type": "string", "enum": ["blocker", "nit"]},
            "target": _s(),
            "body": _s(),
            "falsifier": _s(),
            "tool_output": _s(),
            "verified_tool_output": _s(),
            "new_evidence": _s(),
            "evidence_ref": _s(),
            **_REVIEW_VERDICT_PROPS,
        },
        "required": ["action"],
    },
}

HIVE_SCOPE = {
    "name": "hive_scope",
    "description": (
        "Launch/control swarms: action='launch' (goal,pin_sources,steps), 0=unlimited. "
        "Opt: coordinator_opt_in,domain_pack,max_members,max_epochs,campaign_id,force_new."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": [
                    "status", "list", "retire", "cancel", "open", "launch", "resize", "close", "reopen",
                    "suspend", "resume", "fork", "integrate",
                    "budget", "limits", "set_limits", "unfreeze", "config", "plugin_config",
                    "inspect", "step_control", "member_control",
                    "campaign_open", "campaign_status", "campaign_next_epoch",
                    "campaign_pause", "campaign_resume", "backlog_add", "backlog_list",
                    "audit_verify", "approvals_list", "approval_resolve",
                    "ack_root_changes", "history", "inspect_archive", "capabilities",
                ],
            },
            "goal": _s(),
            "summary": _s(),
            "steps": {
                "type": "array",
                "description": "DAG (contract->parallel->synthesis->verifier;<=2KB).",
                "items": {
                    "type": "object",
                    "properties": {
                        "name": _s(),
                        "role": _s(),
                        "objective": _s(),
                        "paths": _arr(),
                        "review_paths": _arr(),
                        "read_only": _b(),
                        "depends_on_indices": {"type": "array", "items": {"type": "integer"}},
                        "depends_on": _arr(),
                        "subscribe_facts": _arr(),
                        "workstream": _s(),
                        "evidence_cmd": _s(),
                    },
                    "required": ["role", "objective"],
                },
            },
            "pin_sources": {"type": "array", "description": "Spec paths."},
            "needs_coordinator": _b(),
            "topology": _s(),
            "cwd": _s(),
            "reason": _s(),
            "scope_id": _s(),
            "target": {"type": ["string", "null"], "description": "'all_settled' for retire."},
            "targets": _arr(),
            "op": {
                "type": "string",
                "description": "step_control:skip|cancel|reset_attempts|unblock|reset|retry|pause|resume|dispatch; member_control:pause|resume|retire|nudge; config:get|set|reset",
            },
            "key": _s(),
            "value": {"description": "Value."},
            "step_id": _i(),
            "member": _s(),
            "requeue_steps": _b(),
            "parent_scope_id": _s(),
            "parent_step_id": _i(),
            "max_tokens": _i(),
            "max_uncached_tokens": _i(),
            "max_cost_usd": {"type": "number"},
            "max_wall_seconds": _i(),
            "max_files_changed": _i(),
            "clear_all": _b(),
            "unlimited": _b(),
            "clear_limits": _b(),
            "raise_multiplier": {"type": "number"},
            "freeze_action": {"type": "string", "enum": ["warn", "pause_workers", "pause_all"]},
            "mode": {
                "type": "string",
                "enum": ["bounded", "metric", "overnight"],
                "description": "coordinator_opt_in.",
            },
            "wait": {"type": "boolean", "default": False, "description": "Block for receipt."},
            "force": _b(),
        },
        "required": ["action"],
    },
}
_ROLES_ENUM = [
    "coordinator", "lead", "planner", "secretary", "coder", "architect", "debugger",
    "security", "perf", "devops", "refinery", "verifier", "auditor", "breaker",
    "critic", "researcher", "librarian", "briefer", "analyst", "strategist",
    "synthesizer", "designer", "documenter", "editor", "chore",
]

_WORKER_ITEM_PROPS = {
    "name": _s(),
    "role": {"type": "string", "enum": _ROLES_ENUM},
    "brief": _s(),
    "paths": _arr(),
    "review_paths": _arr(),
    "workstream": _s(),
    "read_only": _b(),
    "depends_on": _arr(),
    "model_tier": _s(),
    "acceptance_cmd": _s(),
    "step_id": {"type": "integer", "minimum": 1},
    "max_attempts": _i(),
    "contract_schema": _o(),
    "isolation": {"type": "string", "enum": ["auto", "worktree", "shared_claims"]},
    "fresh": _b(),
    "allow_dep_install": _b(),
    "required_fields": _arr(),
}

HIVE_SPAWN = {
    "name": "hive_spawn",
    "description": (
        "Add @name teammate or workers=[...]. Judges (verifier/auditor/breaker/critic/security) are read-only: use review_paths, never paths."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "name": _s(),
            "role": {"type": "string", "enum": _ROLES_ENUM},
            "step_id": {"type": "integer", "minimum": 1},
            "brief": _s(),
            "paths": _arr(),
            "review_paths": _arr(),
            "read_only": _b(),
            "workstream": _s(),
            "depends_on": _arr(),
            "model_tier": _s(),
            "acceptance_cmd": _s(),
            "max_attempts": _i(),
            "contract_schema": _o(),
            "isolation": {
                "type": "string",
                "enum": ["auto", "worktree", "shared_claims"],
                "description": "auto=worktree on git, shared_claims otherwise.",
            },
            "fresh": _b(),
            "allow_dep_install": _b(),
            "required_fields": _arr(),
            "race_group": _s(),
            "workers": {
                "type": "array",
                "description": "Batch.",
                "items": {
                    "type": "object",
                    "properties": _WORKER_ITEM_PROPS,
                    "required": ["name", "role", "brief"],
                },
            },
            "scope_id": _s(),
        },
    },
}

LEAF_SCHEMAS = (HIVE_SUBMIT,)
COLLAB_SCHEMAS = (HIVE_POST, HIVE_INBOX, HIVE_MEMORY, HIVE_ARTIFACT, HIVE_TASK, HIVE_REVIEW)
MANAGE_SCHEMAS = (HIVE_SCOPE, HIVE_SPAWN)
ALL_SCHEMAS = (*LEAF_SCHEMAS, *COLLAB_SCHEMAS, *MANAGE_SCHEMAS)
PUBLIC_SCHEMAS = ALL_SCHEMAS

TOOLSET_SCHEMAS = {
    TOOLSET_LEAF: LEAF_SCHEMAS,
    TOOLSET_COLLAB: COLLAB_SCHEMAS,
    TOOLSET_MANAGE: MANAGE_SCHEMAS,
}

# ── Seat-scoped micro-schemas (< 800 tokens) ──────────────────────────────────
# Small standalone models (``radix_shared_prefix: false``) receive a compact schema per seat;
# parallel waves keep the full Radix-identical Stratum-0 schemas by default.
MICRO_SCHEMA_MAX_TOKENS = 800


def _micro(name: str, description: str, props: dict, required: tuple[str, ...] = ()) -> dict:
    params: dict = {"type": "object", "properties": props}
    if required:
        params["required"] = list(required)
    return {
        "name": name,
        "description": description,
        "parameters": params,
    }


MICRO_SUBMIT = _micro(
    "hive_submit",
    "Finish.",
    {
        "outcome": {"type": "string", "enum": ["done", "pass", "fail", "blocked", "needs_info"]},
        "summary": _s(),
        "step_id": _i(),
        "target": _s(),
        "files": _arr(),
        "evidence": _arr(),
        "artifacts": _arr(),
        "facts": _arr(),
        "checklist_completed": _arr(),
        "handoff": _o(),
        "resolved_falsifiers": _arr(),
        "attachments": _arr(),
        "verdict_data": _o(),
    },
)
MICRO_POST = _micro(
    "hive_post",
    "Post.",
    {"to": _s(), "message": _s(), "kind": {"type": "string", "enum": ["info", "need_decision", "verdict", "steer"]}, "decision": _b(), "attachments": _arr()},
)
MICRO_INBOX = _micro(
    "hive_inbox",
    "Inbox.",
    {"since_seq": _i(), "limit": _i(), "channel": _s(), "thread_id": _s(), "compact": _b()},
)
MICRO_MEMORY = _micro(
    "hive_memory",
    "Query, record, verify, dispute, or retract shared facts.",
    {
        "action": {
            "type": "string",
            "enum": [
                "query", "put", "verify", "dispute", "retract", "list", "get", "read",
                "search", "set", "add", "store", "write", "delete", "remove",
            ],
        },
        "key": _s(),
        "value": {"description": "Fact value for 'put'."},
        "kind": _s(),
        "namespace": _s(),
        "fact_id": _i(),
        "verdict": _s(),
        "query": _s(),
    },
)
MICRO_ARTIFACT = _micro(
    "hive_artifact",
    "Publish, list, fetch, slice, or annotate artifacts.",
    {"action": {"type": "string", "enum": ["publish", "list", "fetch", "get", "slice", "annotate"]}, "kind": _s(), "name": _s(), "path": _s(), "content": _s(), "artifact_id": _i(), "max_chars": _i(), "body": _s()},
    ("action",),
)
MICRO_TASK = _micro(
    "hive_task",
    "DAG.",
    {
        "action": {
            "type": "string",
            "enum": [
                "dag", "claim", "split", "plan_steps", "cancel", "reparent",
                "skip", "requeue", "lease", "checkpoint", "adopt_winner",
                "pause_step", "resume_step", "request_helper",
            ],
        },
        "filter": {"type": "string", "enum": ["ready", "mine", "all"]},
        "task": _s(),
        "step_id": _i(),
        "helper": {"type": "string", "enum": ["toolsmith", "briefer", "chore"]},
        "brief": _s(),
        "summary": _s(),
        "paths": _arr(),
        "steps": _arr(),
        "op": {"type": "string", "enum": ["renew", "release", "transfer", "history", "wait_status", "wait_cancel"]},
    },
    ("action",),
)
MICRO_REVIEW = _micro(
    "hive_review",
    "Peer reviews: blinded voting, change requests, quorum convergence.",
    {"action": {"type": "string", "enum": ["open", "commit", "critique", "vote", "resolve", "status"]}, "review_id": _i(), "artifact_ref": _s(), "decision": {"type": "string", "enum": ["approve", "request_changes", "abstain"]}, "target": _s(), "body": _s(), "verdict_data": _o()},
    ("action",),
)
MICRO_SCOPE = _micro(
    "hive_scope",
    "Scope.",
    {
        "action": {
            "type": "string",
            "enum": [
                "status", "list", "retire", "cancel", "open", "launch", "resize", "close", "reopen",
                "suspend", "resume", "fork", "integrate",
                "budget", "limits", "set_limits", "unfreeze", "config", "plugin_config",
                "inspect", "step_control", "member_control",
                "campaign_open", "campaign_status", "campaign_next_epoch",
                "campaign_pause", "campaign_resume", "backlog_add", "backlog_list",
                "audit_verify", "approvals_list", "approval_resolve",
                "ack_root_changes", "history", "inspect_archive", "capabilities",
            ],
        },
        "target": {"type": ["string", "null"]},
        "scope_id": _s(),
        "goal": _s(),
        "pin_sources": _arr(),
        "steps": _arr(),
        "needs_coordinator": _b(),
        "topology": _s(),
        "wait": _b(),
        "summary": _s(),
        "op": _s(),
        "key": _s(),
        "value": {},
        "step_id": _i(),
        "member": _s(),
    },
    ("action",),
)
MICRO_SPAWN = _micro(
    "hive_spawn",
    "Spawn.",
    {"name": _s(), "role": _s(), "brief": _s(), "paths": _arr(), "review_paths": _arr(), "depends_on": _arr(), "workstream": _s(), "read_only": _b(), "workers": _arr(), "scope_id": _s()},
)

MICRO_SCHEMAS: dict[str, dict] = {
    "hive_submit": MICRO_SUBMIT,
    "hive_post": MICRO_POST,
    "hive_inbox": MICRO_INBOX,
    "hive_memory": MICRO_MEMORY,
    "hive_artifact": MICRO_ARTIFACT,
    "hive_task": MICRO_TASK,
    "hive_review": MICRO_REVIEW,
    "hive_scope": MICRO_SCOPE,
    "hive_spawn": MICRO_SPAWN,
}

SEAT_MICRO_SCHEMAS: dict[str, tuple[str, ...]] = {
    "primary": ("hive_scope", "hive_spawn", "hive_post", "hive_inbox", "hive_task"),
    "coordinator": ("hive_task", "hive_spawn", "hive_post", "hive_inbox", "hive_submit", "hive_scope"),
    "lead": ("hive_task", "hive_spawn", "hive_post", "hive_inbox", "hive_submit", "hive_scope"),
    "worker": ("hive_submit", "hive_post", "hive_inbox", "hive_memory", "hive_artifact", "hive_task"),
    "helper": ("hive_submit", "hive_post", "hive_inbox", "hive_memory"),
    "judge": ("hive_submit", "hive_inbox", "hive_post", "hive_artifact", "hive_review", "hive_memory"),
}

TOOLSET_MICRO_SCHEMAS = {
    TOOLSET_LEAF: (MICRO_SUBMIT,),
    TOOLSET_COLLAB: (MICRO_POST, MICRO_INBOX, MICRO_MEMORY, MICRO_ARTIFACT, MICRO_TASK, MICRO_REVIEW),
    TOOLSET_MANAGE: (MICRO_SCOPE, MICRO_SPAWN),
}


def estimate_schema_tokens(schema: object) -> int:
    """Conservative token estimate (4 chars/token or whitespace words) for a schema object."""
    text = json.dumps(schema, separators=(",", ":"), ensure_ascii=False)
    if not text:
        return 0
    return max((len(text) + 3) // 4, len(text.split()))


def micro_schema(name: str) -> dict:
    """Return the compact micro-schema for one of the 9 ``hive_*`` tools (or {})."""
    return dict(MICRO_SCHEMAS.get(str(name or "").strip(), {}))


# ── Push-only leaf schemas ────────────────────────────────────────────────────
#: Management/polling/scratchpad tools omitted from leaf-builder schemas in structured modes.
#: Leaf protocol diet: hive_submit (+ hive_post strictly for a real blocker).
PUSH_ONLY_EXCLUDED_TOOLS: tuple[str, ...] = (
    "hive_inbox",
    "hive_task",
    "hive_memory",
    "hive_artifact",
    "hive_review",
)

#: Judge projection: a verifier sees only ``hive_submit`` — ``hive_submit(outcome=...)``
#: already posts the verdict card automatically, so no inbox/post narration is needed.
JUDGE_PROJECTED_TOOLS: tuple[str, ...] = ("hive_submit",)

#: Modes where leaf makers get pushed context instead of polling the board/task graph.
STRUCTURED_PUSH_ONLY_MODES: tuple[str, ...] = (
    "solo", "sequential", "parallel", "pyramid", "hierarchical", "p4_ring",
    "generator_critic", "iterative_refinement", "router", "magentic", "hitl",
)
#: Decentralized peer topologies that keep hive_inbox/hive_task for peers.
DECENTRALIZED_PEER_MODES: tuple[str, ...] = ("group_chat", "handoff", "blackboard")

try:
    from _policies.profiles import (
        JUDGE_ROLE_NAMES as _JUDGE_ROLE_NAMES,
        MANAGER_ROLE_NAMES as _MANAGER_ROLE_NAMES,
    )
except Exception:
    try:
        from ._policies.profiles import (  # type: ignore[no-redef]
            JUDGE_ROLE_NAMES as _JUDGE_ROLE_NAMES,
            MANAGER_ROLE_NAMES as _MANAGER_ROLE_NAMES,
        )
    except Exception:
        _MANAGER_ROLE_NAMES = frozenset({"coordinator", "lead"})
        _JUDGE_ROLE_NAMES = frozenset({"verifier", "critic", "breaker", "auditor", "security", "judge", "reviewer"})

_MODE_ALIASES = {
    "p4-ring": "p4_ring", "p4ring": "p4_ring", "p4": "p4_ring",
    "pyramid_ring": "p4_ring", "tree": "pyramid", "multi_tier": "pyramid",
    "org_chart": "pyramid", "generatorcritic": "generator_critic",
    "maker_critic": "generator_critic", "iterative": "iterative_refinement",
    "refinement": "iterative_refinement", "groupchat": "group_chat",
    "hand_off": "handoff", "baton": "handoff", "baton_pass": "handoff",
    "room": "group_chat", "stigmergy": "blackboard", "reactive": "blackboard",
    "event_driven": "blackboard", "adaptive": "magentic", "dual_ledger": "magentic",
    "human_in_the_loop": "hitl", "human": "hitl",
}


def normalize_leaf_mode(value: object) -> str:
    """Normalize a topology/mode name (``P4-Ring``, ``baton``, ``hierarchical`` …)."""
    raw = str(value or "").strip().lower()
    if not raw or raw == "auto":
        return ""
    norm = raw.replace(" ", "_")
    return _MODE_ALIASES.get(norm, _MODE_ALIASES.get(raw, norm))


def is_push_only_leaf_mode(mode: object) -> bool:
    """True when a leaf maker in *mode* should receive pushed context instead of polling.

    Decentralized peer topologies (``group_chat``/``handoff``/``blackboard``) keep
    ``hive_inbox``/``hive_task``; every structured mode (``solo``/``sequential``/``parallel``/
    ``pyramid``/``p4_ring``/``generator_critic``/``iterative_refinement`` …) is push-only. An
    unset/``auto`` topology defaults to structured (``solo``) — the historical default.
    """
    norm = normalize_leaf_mode(mode)
    if not norm:
        return True
    if norm in DECENTRALIZED_PEER_MODES:
        return False
    return True


def topology_mode_from(scope: object = None, step_pkt: object = None) -> str:
    """Best-effort topology/mode name from a scope row and/or a step work packet."""
    candidates: list[object] = []
    if isinstance(scope, dict):
        raw_ls = scope.get("loop_spec_json")
        if isinstance(raw_ls, str) and raw_ls.strip():
            try:
                parsed = json.loads(raw_ls)
            except Exception:
                parsed = {}
        elif isinstance(raw_ls, dict):
            parsed = raw_ls
        else:
            parsed = {}
        if isinstance(parsed, dict):
            for key in ("topology", "selected_topology", "orchestration_mode", "topology_requested"):
                candidates.append(parsed.get(key))
        for key in ("topology", "selected_topology", "orchestration_mode"):
            candidates.append(scope.get(key))
    if isinstance(step_pkt, dict):
        for key in ("topology", "orchestration_mode", "mode"):
            candidates.append(step_pkt.get(key))
    for cand in candidates:
        if str(cand or "").strip() and str(cand).strip().lower() != "auto":
            return normalize_leaf_mode(cand)
    return ""


def is_leaf_push_only(
    scope: object = None,
    step_pkt: object = None,
    role_profile: object = "",
    *,
    can_manage: bool = False,
    can_judge: bool = False,
) -> bool:
    """True when this seat is a leaf maker in a structured (push-only) execution mode."""
    role = str(role_profile or "").strip().lower()
    if can_manage or can_judge or role in _MANAGER_ROLE_NAMES or role in _JUDGE_ROLE_NAMES:
        return False
    return is_push_only_leaf_mode(topology_mode_from(scope, step_pkt))


def push_only_schema_names(seat: str = "worker") -> tuple[str, ...]:
    key = str(seat or "").strip().lower()
    names = SEAT_MICRO_SCHEMAS.get(key) or SEAT_MICRO_SCHEMAS["worker"]
    return tuple(name for name in names if name not in PUSH_ONLY_EXCLUDED_TOOLS)


def judge_projected_schema_names() -> tuple[str, ...]:
    """Ordered ``hive_*`` names a judge (verifier/critic/breaker/auditor) should see."""
    return tuple(n for n in JUDGE_PROJECTED_TOOLS if n in MICRO_SCHEMAS)


def judge_projected_schemas() -> tuple[dict, ...]:
    """Judge-projected micro-schemas (``hive_submit`` only; no inbox/post narration)."""
    return tuple(MICRO_SCHEMAS[n] for n in judge_projected_schema_names())


def projected_schema_names(seat: str, *, push_only: bool = False, judge_projected: bool = False) -> tuple[str, ...]:
    """Role-projected ``hive_*`` names: judge -> submit only; push-only leaf -> submit+blocker post."""
    key = str(seat or "").strip().lower()
    if judge_projected or key == "judge":
        return judge_projected_schema_names()
    if push_only:
        return push_only_schema_names(key)
    return tuple(SEAT_MICRO_SCHEMAS.get(key) or SEAT_MICRO_SCHEMAS["worker"])


def micro_schemas_for_seat(seat: str, *, push_only: bool = False, judge_projected: bool = False) -> tuple[dict, ...]:
    """Return the seat-scoped micro-schemas (< 800 tokens total) for *seat*.

    ``judge_projected=True`` opts a verifier into the lean judge projection (``hive_submit``
    only); the default seat mapping keeps its historical tools for peer/decentralized modes.
    """
    key = str(seat or "").strip().lower()
    if judge_projected:
        names = judge_projected_schema_names()
    else:
        names = SEAT_MICRO_SCHEMAS.get(key) or SEAT_MICRO_SCHEMAS["worker"]
        if push_only:
            names = push_only_schema_names(key)
    return tuple(MICRO_SCHEMAS[name] for name in names if name in MICRO_SCHEMAS)


def seat_schemas(seat: str, *, radix_shared_prefix: bool = True, push_only: bool = False, judge_projected: bool = False) -> tuple[dict, ...]:
    """Full Radix-identical schemas by default; seat micro-schemas only when prefix sharing is off."""
    if radix_shared_prefix:
        return PUBLIC_SCHEMAS
    return micro_schemas_for_seat(seat, push_only=push_only, judge_projected=judge_projected)


# ── Canonical Radix Stratum-0 tool schema ─────────────────────────────────────
# Every agent of every seat shares the same canonical schema bytes at the head of its prompt
# (Stratum 0). ``sort_keys`` + compact separators + the fixed PUBLIC_SCHEMAS order make the
# rendered JSON byte-for-byte deterministic across seats and processes.
RADIX_SCHEMA_VERSION = 1


def canonical_tool_schemas() -> list[dict]:
    """Return a deep, key-sorted copy of the nine canonical ``hive_*`` schemas."""
    return json.loads(json.dumps(list(PUBLIC_SCHEMAS), sort_keys=True, ensure_ascii=False))


def canonical_tool_schema_json() -> str:
    """Byte-identical compact JSON for the canonical Stratum-0 tool schema block."""
    return json.dumps(list(PUBLIC_SCHEMAS), sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def canonical_tool_schema_digest() -> str:
    """Stable SHA-256 digest of the canonical Stratum-0 tool schema bytes."""
    import hashlib

    return hashlib.sha256(canonical_tool_schema_json().encode("utf-8")).hexdigest()
