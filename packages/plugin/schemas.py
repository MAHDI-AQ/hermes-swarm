"""Tool schemas for hermes-swarm v8.0 — 8 flat hive_* tools across 3 toolsets."""

from __future__ import annotations

TOOLSET_LEAF = "swarm-leaf"
TOOLSET_COLLAB = "swarm-collab"
TOOLSET_MANAGE = "swarm-manage"


HIVE_SUBMIT = {
    "name": "hive_submit",
    "description": (
        "Active swarm only: submit deliverable or verifier verdict ('PASS'|'FAIL'), "
        "mark step done, and park in waiting ($0 tokens)."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "status": {"type": "string", "description": "done | fail | pass | blocked."},
            "summary": {"type": "string", "description": "Deliverable summary or verdict reason (<=2000 chars)."},
            "step_id": {"type": "integer", "description": "Step id (defaults to active step)."},
            "scope_id": {"type": "string", "description": "Scope id."},
            "verdict": {"type": "string", "description": "Verifier only: PASS or FAIL."},
            "files_changed": {"type": "array", "items": {"type": "string"}, "description": "Modified paths."},
            "evidence_refs": {"type": "array", "items": {"type": "string"}, "description": "Test commands/refs."},
        },
        "required": ["status", "summary"],
    },
}

HIVE_ESCALATE = {
    "name": "hive_escalate",
    "description": "Active swarm only: route blocker (worker->@coordinator, coord->@primary; to='human' root-owner only).",
    "parameters": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "description": "open | resolve | up | list (default open)."},
            "question": {"type": "string", "description": "Decision needed (for open)."},
            "tried": {"type": "string", "description": "Approaches tried."},
            "answer": {"type": "string", "description": "Decision text (for resolve)."},
            "to": {"type": "string", "description": "'coordinator' | 'primary' | 'human' (root-owner only)."},
            "step_id": {"type": "integer", "description": "Step id."},
            "scope_id": {"type": "string", "description": "Scope id."},
        },
        "required": ["action"],
    },
}

HIVE_INBOX = {
    "name": "hive_inbox",
    "description": "Active swarm only: read bounded scope messages (advances read cursor).",
    "parameters": {
        "type": "object",
        "properties": {
            "scope_id": {"type": "string", "description": "Scope id."},
            "channel": {"type": "string", "description": "Channel filter (default 'main'; '*' all)."},
            "limit": {"type": "integer", "description": "Max messages (1-25, default 10)."},
            "since_seq": {"type": "integer", "description": "Read after seq."},
            "advance": {"type": "boolean", "description": "Advance read cursor (default true)."},
        },
        "required": [],
    },
}

HIVE_POST = {
    "name": "hive_post",
    "description": "Swarm: post to board (@name wakes/steers; @all queues).",
    "parameters": {
        "type": "object",
        "properties": {
            "body": {"type": "string", "description": "Message text (<=6000 chars)."},
            "kind": {"type": "string", "description": "info|need_decision|verdict|steer (default info)."},
            "to": {"type": "string", "description": "Name, session id, owner, or all."},
            "channel": {"type": "string", "description": "Channel (default main)."},
            "grant_paths": {"type": "array", "items": {"type": "string"}, "description": "Authority: add writable paths."},
            "scope_id": {"type": "string", "description": "Scope id."},
        },
        "required": ["body"],
    },
}

HIVE_CLAIM = {
    "name": "hive_claim",
    "description": "Swarm: claim, release, or list exclusive leases.",
    "parameters": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "description": "claim | release | list."},
            "item": {"type": "string", "description": "Path/resource key."},
            "ttl": {"type": "integer", "description": "TTL s (600, max 3600)."},
            "scope_id": {"type": "string", "description": "Scope id."},
        },
        "required": ["action"],
    },
}

HIVE_SCOPE = {
    "name": "hive_scope",
    "description": (
        "OPT-IN ONLY: Use ONLY if /swarm invoked, swarm requested, or active swarm exists "
        "(NEVER unprompted). Manage scope: open|plan|status|close."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "description": "open | plan | status | close."},
            "scope_id": {"type": "string", "description": "Scope id."},
            "tier": {"type": "string", "description": "open: A|B|C."},
            "goal": {"type": "string", "description": "open: goal."},
            "constraints": {"type": "string", "description": "open: constraints."},
            "acceptance": {"type": "string", "description": "open: criteria."},
            "parent_scope_id": {"type": "string", "description": "open: parent scope."},
            "parent_step_id": {"type": "integer", "description": "open: parent step."},
            "owner": {"type": "string", "description": "open: lead/owner."},
            "workstream": {"type": "string", "description": "Workstream."},
            "max_members": {"type": "integer", "description": "open: member cap."},
            "steps": {
                "type": "array",
                "items": {"type": "object"},
                "description": "plan: [{name,role_profile,objective,allowed_paths,workstream,acceptance_cmd,depends_on}].",
            },
            "summary": {"type": "string", "description": "close: summary."},
            "force": {"type": "boolean", "description": "close: force."},
            "include_messages": {"type": "boolean", "description": "status: msgs."},
        },
        "required": ["action"],
    },
}

HIVE_SPAWN = {
    "name": "hive_spawn",
    "description": (
        "OPT-IN ONLY: Use ONLY in /swarm or active swarm (NEVER unprompted). "
        "Spawn @name teammate."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "role_profile": {
                "type": "string",
                "description": "coordinator|lead|architect|strategist|librarian|coder|designer|documenter|auditor|verifier|refinery|researcher|briefer.",
            },
            "objective": {"type": "string", "description": "Task brief."},
            "name": {
                "type": "string",
                "description": "Handle e.g. storage, verifier.",
            },
            "scope_id": {"type": "string", "description": "Scope id."},
            "step_id": {"type": "integer", "description": "Retry step id."},
            "allowed_paths": {"type": "array", "items": {"type": "string"}, "description": "Writable paths."},
            "read_only": {"type": "boolean", "description": "Lock writes."},
            "workstream": {"type": "string", "description": "Workstream."},
            "acceptance_cmd": {"type": "string", "description": "Check command."},
            "depends_on": {"type": "array", "items": {"type": "integer"}, "description": "Prereq steps."},
            "model_tier": {"type": "string", "description": "Model tier."},
            "requires_verdict": {"type": "boolean", "description": "Require verdict."},
            "ephemeral": {"type": "boolean", "description": "1-turn only."},
            "durable": {"type": "boolean", "description": "Kanban bridge."},
        },
        "required": ["role_profile", "objective"],
    },
}

HIVE_WAKE = {
    "name": "hive_wake",
    "description": "Swarm: wake, steer, cancel, retire, or wait.",
    "parameters": {
        "type": "object",
        "properties": {
            "target": {"type": "string", "description": "Member, session, or step_id."},
            "action": {"type": "string", "description": "wake | steer | cancel | retire | wait."},
            "message": {"type": "string", "description": "Instruction or reason."},
            "grant_paths": {"type": "array", "items": {"type": "string"}, "description": "steer: add writable paths."},
            "timeout_s": {"type": "integer", "description": "wait seconds (1-60)."},
            "scope_id": {"type": "string", "description": "Scope id."},
        },
        "required": ["action"],
    },
}

LEAF_SCHEMAS = (HIVE_SUBMIT, HIVE_ESCALATE, HIVE_INBOX)
COLLAB_SCHEMAS = (HIVE_POST, HIVE_CLAIM)
MANAGE_SCHEMAS = (HIVE_SCOPE, HIVE_SPAWN, HIVE_WAKE)
ALL_SCHEMAS = (*LEAF_SCHEMAS, *COLLAB_SCHEMAS, *MANAGE_SCHEMAS)

TOOLSET_SCHEMAS = {
    TOOLSET_LEAF: LEAF_SCHEMAS,
    TOOLSET_COLLAB: COLLAB_SCHEMAS,
    TOOLSET_MANAGE: MANAGE_SCHEMAS,
}
