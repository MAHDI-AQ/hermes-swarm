"""Tool schemas for hermes-swarm v7.1 — 8 flat hive_* tools across 3 toolsets."""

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
    "description": "Active swarm only: post to board. @name wakes parked teammates or steers active ones; @all queues unread.",
    "parameters": {
        "type": "object",
        "properties": {
            "body": {"type": "string", "description": "Message body (<=6000 chars)."},
            "kind": {"type": "string", "description": "info | need_decision | verdict | steer (default info)."},
            "to": {"type": "string", "description": "Addressee: name, session id, owner, or all."},
            "channel": {"type": "string", "description": "Channel (default 'main')."},
            "scope_id": {"type": "string", "description": "Scope id."},
        },
        "required": ["body"],
    },
}

HIVE_CLAIM = {
    "name": "hive_claim",
    "description": "Active swarm only: claim, release, or list exclusive leases in a scope.",
    "parameters": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "description": "claim | release | list."},
            "item": {"type": "string", "description": "Path/resource key."},
            "ttl": {"type": "integer", "description": "TTL seconds (default 600, max 3600)."},
            "scope_id": {"type": "string", "description": "Scope id."},
        },
        "required": ["action"],
    },
}

HIVE_SCOPE = {
    "name": "hive_scope",
    "description": (
        "OPT-IN ONLY: Use ONLY when user invoked /swarm, asked for a swarm, or has an active swarm "
        "(NEVER unprompted for normal questions/research/delegate_task). Manage scope: open (A/B/C), plan, status, close."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "description": "open | plan | status | close."},
            "scope_id": {"type": "string", "description": "Scope id."},
            "tier": {"type": "string", "description": "For open: A | B | C (default B)."},
            "goal": {"type": "string", "description": "For open: vision goal."},
            "constraints": {"type": "string", "description": "For open: constraints."},
            "acceptance": {"type": "string", "description": "For open: done criteria."},
            "parent_scope_id": {"type": "string", "description": "For open: parent scope."},
            "parent_step_id": {"type": "integer", "description": "For open: parent step."},
            "max_members": {"type": "integer", "description": "For open: member cap."},
            "steps": {
                "type": "array",
                "items": {"type": "object"},
                "description": "For plan: [{name, role_profile, objective, allowed_paths, acceptance_cmd, depends_on}].",
            },
            "summary": {"type": "string", "description": "For close: summary."},
            "force": {"type": "boolean", "description": "For close: bypass gates."},
            "include_messages": {"type": "boolean", "description": "For status: include recent msgs."},
        },
        "required": ["action"],
    },
}

HIVE_SPAWN = {
    "name": "hive_spawn",
    "description": (
        "OPT-IN ONLY: Use ONLY inside /swarm or an active swarm (NEVER unprompted). "
        "Find-or-Spawn persistent teammate (@name); ephemeral=false default."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "role_profile": {
                "type": "string",
                "description": "coordinator | lead | briefer | coder | documenter | verifier | refinery (or engineer, developer, researcher, architect).",
            },
            "objective": {"type": "string", "description": "Task/domain brief."},
            "name": {
                "type": "string",
                "description": "Persistent teammate name (e.g. storage, cli, verifier, briefer).",
            },
            "scope_id": {"type": "string", "description": "Scope id."},
            "step_id": {"type": "integer", "description": "Existing pending step id."},
            "allowed_paths": {"type": "array", "items": {"type": "string"}, "description": "Writable path globs."},
            "acceptance_cmd": {"type": "string", "description": "Lane-local check command."},
            "depends_on": {"type": "array", "items": {"type": "integer"}, "description": "Prerequisite step ids."},
            "model_tier": {"type": "string", "description": "swarm_model_tiers key."},
            "requires_verdict": {"type": "boolean", "description": "Require verifier PASS (default false)."},
            "ephemeral": {"type": "boolean", "description": "Auto-retire after 1 turn (default false)."},
            "durable": {"type": "boolean", "description": "Bridge to Kanban."},
        },
        "required": ["role_profile", "objective"],
    },
}

HIVE_WAKE = {
    "name": "hive_wake",
    "description": "Active swarm only: wait, wake, steer, cancel, or retire a teammate.",
    "parameters": {
        "type": "object",
        "properties": {
            "target": {"type": "string", "description": "Member name, session, step_id, or '*' for wait."},
            "action": {"type": "string", "description": "wait | wake | steer | cancel | retire."},
            "message": {"type": "string", "description": "Instruction or reason."},
            "timeout_s": {"type": "integer", "description": "For wait: seconds (1-60, default 30)."},
            "scope_id": {"type": "string", "description": "Scope id."},
        },
        "required": ["target", "action"],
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
