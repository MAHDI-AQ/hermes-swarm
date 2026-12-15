"""Tool schemas for hermes-swarm — 9 orthogonal hive_* tools across 3 toolsets.

Cold-chat token diet (v27 CTX-01/CTX-10): every tool, action, and property is preserved.
Property descriptions survive only where the name alone is ambiguous (enum semantics,
defaults, or nested shapes); tool descriptions stay one short clause each because they are
the model's only tool-selection signal in a cold, non-swarm chat.
"""

from __future__ import annotations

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
    "description": "Paths, IDs, or {path,kind,name}.",
}

_STRUCTURED_VERDICT_PROPS = {
    "verdict_data": {"type": "object", "description": "Verdict {target, status, falsifier, gaps}."},
    "checks": {"type": "array", "description": "Checks {cmd, exit_code, output_summary}."},
    "artifacts_produced": _arr(),
    "structured_output": {"type": "object"},
    "contract_schema": {"type": "object"},
    "required_fields": _arr(),
}


HIVE_SUBMIT = {
    "name": "hive_submit",
    "description": "Finish a step: report done/pass/fail/blocked (not chatter).",
    "parameters": {
        "type": "object",
        "properties": {
            "outcome": {
                "type": "string",
                "enum": ["done", "pass", "fail", "blocked", "needs_info"],
                "description": "Builders: done/blocked; judges: pass/fail/needs_info.",
            },
            "step_id": {"type": "integer"},
            "summary": _s(),
            "target": _s(),
            "targets": _arr(),
            "files": _arr(),
            "evidence": _arr(),
            "attachments": _ATTACHMENTS_PROP,
            "claims": {"type": "array"},
            **_STRUCTURED_VERDICT_PROPS,
        },
        "required": [],
    },
}

HIVE_POST = {
    "name": "hive_post",
    "description": "Post a message/decision; @name wakes a teammate, @all broadcasts.",
    "parameters": {
        "type": "object",
        "properties": {
            "to": {"type": "string", "description": "'@api', '@parent', 'all', 'human'."},
            "message": _s(),
            "kind": {"type": "string", "enum": ["info", "need_decision", "verdict", "steer"]},
            "attachments": _ATTACHMENTS_PROP,
            "reply_to": {"type": "integer"},
            "thread_id": _s(),
            "channel": _s(),
            "urgency": {"type": "string", "enum": ["normal", "high", "blocking"]},
            "pin": _b(),
            "decision": _b(),
            "resolves": {"type": "integer"},
            "grant_paths": {"type": "array"},
        },
    },
}

HIVE_INBOX = {
    "name": "hive_inbox",
    "description": "Read board messages and attachments since the last seen seq.",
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
    "description": "Query, record, verify, or retract shared blackboard facts.",
    "parameters": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": [
                    "query", "put", "verify", "retract",
                    "list", "get", "read", "search", "set", "add", "store", "write", "delete", "remove",
                ],
            },
            "key": _s(),
            "value": {"description": "Fact value for 'put'."},
            "kind": {
                "type": "string",
                "enum": ["env", "port", "schema", "contract", "cmd", "decision", "artifact", "convention"],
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
    "description": "Publish, list, fetch, slice, or annotate versioned artifacts.",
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
            "limit": _i(),
        },
        "required": ["action"],
    },
}

_STEP_ITEM_PROPS = {
    "name": _s(),
    "objective": _s(),
    "role": _s(),
    "paths": _arr(),
    "depends_on": _arr(),
    "workstream": _s(),
    "read_only": _b(),
    "acceptance_cmd": _s(),
    "contract_schema": _o(),
    "required_fields": _arr(),
}

_STEP_ITEM_SCHEMA = {"type": "object", "properties": _STEP_ITEM_PROPS, "required": ["name", "objective"]}

HIVE_TASK = {
    "name": "hive_task",
    "description": "DAG view; claim/plan/split/reparent/skip/requeue; leases; checkpoint.",
    "parameters": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": [
                    "dag", "claim", "split", "plan_steps", "cancel", "reparent",
                    "skip", "requeue", "lease", "checkpoint", "adopt_winner",
                    "pause_step", "resume_step",
                ],
            },
            "filter": {"type": "string", "enum": ["ready", "mine", "all"]},
            "task": _s(),
            "step_id": {"type": "integer", "minimum": 1},
            "role": _s(),
            "paths": _arr(),
            "subtasks": {"type": "array", "items": _STEP_ITEM_SCHEMA},
            "steps": {"type": "array", "description": "Alias for subtasks (same item shape)."},
            "depends_on": _arr(),
            "reason": _s(),
            "op": {
                "type": "string",
                "enum": ["renew", "release", "transfer", "history", "wait_status", "wait_cancel"],
                "description": "wait_status lists parked claim waits.",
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
    "description": "Peer reviews: blinded voting, change requests, quorum convergence.",
    "parameters": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["open", "critique", "vote", "resolve", "status"]},
            "review_id": {"type": "integer"},
            "artifact_ref": _s(),
            "reviewers": _arr(),
            "rubric": _arr(),
            "quorum_mode": {"type": "string", "enum": ["majority", "super", "unanimous"]},
            "min_votes": _i(),
            "blind": _b(),
            "ab_swap": _b(),
            "max_rounds": _i(),
            "decision": {"type": "string", "enum": ["approve", "request_changes", "abstain"]},
            "severity": {"type": "string", "enum": ["blocker", "nit"]},
            "target": _s(),
            "body": _s(),
            **_STRUCTURED_VERDICT_PROPS,
        },
        "required": ["action"],
    },
}

HIVE_SCOPE = {
    "name": "hive_scope",
    "description": "Manage swarms, Primary isolation, campaigns, forks, audits, approvals.",
    "parameters": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": [
                    "status", "list", "retire", "cancel", "open", "launch", "resize", "close", "reopen",
                    "suspend", "resume", "fork", "integrate",
                    "campaign_open", "campaign_status", "campaign_next_epoch",
                    "campaign_pause", "campaign_resume", "backlog_add", "backlog_list",
                    "audit_verify", "approvals_list", "approval_resolve",
                    "ack_root_changes", "history", "inspect_archive", "capabilities",
                ],
            },
            "target": {"type": ["string", "null"]},
            "repo": {"type": "string", "enum": ["current", "all"]},
            "intent": _s(),
            "query": _s(),
            "mine_only": _b(),
            "pinned": _b(),
            "target_swarm_id": _s(),
            "repo_mode": {"type": "string", "enum": ["attach", "queue", "isolated_branch"]},
            "from_seq": _i(),
            "steer_note": _s(),
            "targets": {"type": "array"},
            "force": _b(),
            "compact": _b(),
            "limit": {"type": "integer"},
            "include_vision": _b(),
            "include_messages": _b(),
            "include_children": _b(),
            "include_claim_history": _b(),
            "record_globs": {"type": "array"},
            "tree_cap": {"type": "integer"},
            "domain": {"type": "string", "enum": ["auto", "software", "research", "planning", "design", "writing", "ops"]},
            "domain_pack": _s(),
            "approval_id": {"type": "integer"},
            "status": {"type": "string", "enum": ["approved", "rejected", "pending"]},
            "reason": _s(),
            "campaign_id": _s(),
            "goal": _s(),
            "profile": {"type": "string", "description": "P3..P128 or 'auto'."},
            "workflow": {"type": "string", "description": "Workflow template: tdd, bugfix-fast, security-audit, map-reduce, race-best-of-3, research-brief, or .swarm/workflows/<name>.yaml."},
            "auto_team": {"type": "boolean", "description": "'launch': plan DAG + dispatch turn 1 (default true)."},
            "converging": _b(),
            "apply": _b(),
            "constraints": _s(),
            "summary": _s(),
            "attachments": _ATTACHMENTS_PROP,
            "parent_scope_id": _s(),
            "parent_step_id": {"type": "integer"},
            "scope_id": _s(),
            "mode": {"type": "string", "enum": ["bounded", "metric", "overnight"]},
            "max_epochs": _i(),
            "max_cost_usd": {"type": "number"},
            "target_metric": _o(),
            "backlog_items": _arr(),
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
    "description": "Add a persistent @name teammate (or batch via workers).",
    "parameters": {
        "type": "object",
        "properties": {
            "name": _s(),
            "role": {"type": "string", "enum": _ROLES_ENUM},
            "step_id": {"type": "integer", "minimum": 1},
            "brief": _s(),
            "paths": _arr(),
            "read_only": _b(),
            "workstream": _s(),
            "depends_on": _arr(),
            "model_tier": _s(),
            "acceptance_cmd": _s(),
            "max_attempts": _i(),
            "contract_schema": _o(),
            "isolation": {"type": "string", "enum": ["auto", "worktree", "shared_claims"]},
            "fresh": _b(),
            "allow_dep_install": _b(),
            "required_fields": _arr(),
            "race_group": _s(),
            "workers": {
                "type": "array",
                "description": "Batch: any number of workers.",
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
