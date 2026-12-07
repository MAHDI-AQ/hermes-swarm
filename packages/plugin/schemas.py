"""Tool schemas for hermes-swarm v7.1 — 8 flat hive_* tools across 3 toolsets."""

from __future__ import annotations

TOOLSET_LEAF = "swarm-leaf"
TOOLSET_COLLAB = "swarm-collab"
TOOLSET_MANAGE = "swarm-manage"


HIVE_SUBMIT = {
    "name": "hive_submit",
    "description": (
        "Submit deliverable or verifier verdict, mark step done, and park cleanly in waiting ($0 tokens). "
        "Verifiers pass verdict ('PASS'|'FAIL') with evidence_refs."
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
    "description": "Route blocker: worker->@coordinator, coordinator->@primary; to='human' ONLY from @primary. Supports resolve/list.",
    "parameters": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "description": "open | resolve | up | list (default open)."},
            "question": {"type": "string", "description": "Decision needed (for open)."},
            "tried": {"type": "string", "description": "Approaches already attempted."},
            "answer": {"type": "string", "description": "Decision text (for resolve)."},
            "to": {"type": "string", "description": "Target ('coordinator'|'primary'|'human'; 'human' root-owner only)."},
            "step_id": {"type": "integer", "description": "Step id (defaults to active step)."},
            "scope_id": {"type": "string", "description": "Explicit scope id."},
        },
        "required": ["action"],
    },
}

HIVE_INBOX = {
    "name": "hive_inbox",
    "description": "Read bounded messages for your session in a scope (advances only the read channel cursor).",
    "parameters": {
        "type": "object",
        "properties": {
            "scope_id": {"type": "string", "description": "Explicit scope id."},
            "channel": {"type": "string", "description": "Channel filter (default 'main'; '*' for all)."},
            "limit": {"type": "integer", "description": "Max messages (1-25, default 10)."},
            "since_seq": {"type": "integer", "description": "Read after this seq."},
            "advance": {"type": "boolean", "description": "Advance read cursor (default true)."},
        },
        "required": [],
    },
}

HIVE_POST = {
    "name": "hive_post",
    "description": "Post to board. @name wakes parked teammates or steers active ones; @all queues unread without waking.",
    "parameters": {
        "type": "object",
        "properties": {
            "body": {"type": "string", "description": "Message body (<=2000 chars)."},
            "kind": {"type": "string", "description": "info | need_decision | verdict | steer (default info)."},
            "to": {"type": "string", "description": "Addressee: name, session id, owner, or all."},
            "channel": {"type": "string", "description": "Topic channel (default 'main')."},
            "scope_id": {"type": "string", "description": "Explicit scope id."},
        },
        "required": ["body"],
    },
}

HIVE_CLAIM = {
    "name": "hive_claim",
    "description": "Claim, release, or list exclusive file/resource leases in a scope.",
    "parameters": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "description": "claim | release | list."},
            "item": {"type": "string", "description": "Path or resource key (for claim/release)."},
            "ttl": {"type": "integer", "description": "Lease TTL seconds (default 600, max 3600)."},
            "scope_id": {"type": "string", "description": "Explicit scope id."},
        },
        "required": ["action"],
    },
}

HIVE_SCOPE = {
    "name": "hive_scope",
    "description": "Manage scope: open (Tier A/B/C), plan (optional steps), status (O(k)), or close.",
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
    "description": "Find-or-Spawn persistent teammate (@name). Reuses/wakes existing @name; never clone *-patcher bots. ephemeral=false default.",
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
    "description": "Control or wait on a teammate: wait, wake (resume parked), steer, cancel, or retire.",
    "parameters": {
        "type": "object",
        "properties": {
            "target": {"type": "string", "description": "Member name, child_session, step_id, or '*' for wait."},
            "action": {"type": "string", "description": "wait | wake | steer | cancel | retire (continue=wake)."},
            "message": {"type": "string", "description": "Instruction or reason."},
            "timeout_s": {"type": "integer", "description": "For wait: timeout seconds (1-60, default 30)."},
            "scope_id": {"type": "string", "description": "Explicit scope id."},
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
