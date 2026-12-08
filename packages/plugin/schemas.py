"""Tool schemas for hermes-swarm v9.0 — 5 calm hive_* tools across 3 toolsets."""

from __future__ import annotations

TOOLSET_LEAF = "swarm-leaf"
TOOLSET_COLLAB = "swarm-collab"
TOOLSET_MANAGE = "swarm-manage"


HIVE_SUBMIT = {
    "name": "hive_submit",
    "description": (
        "Report your finished work, verification outcome, or blocker. "
        "Ending your turn after submitting pauses until another teammate addresses you."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "outcome": {
                "type": "string",
                "enum": ["done", "pass", "fail", "blocked", "needs_info"],
                "description": "Use done or blocked for builders; pass, fail, or needs_info for reviewers.",
            },
            "summary": {
                "type": "string",
                "description": "Concise summary of changes, checks run, findings, or blockers.",
            },
            "target": {
                "type": "string",
                "description": "Reviewers only: @name of the teammate being verified.",
            },
            "files": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Workspace files created or modified.",
            },
            "evidence": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Verification commands executed or test results observed.",
            },
        },
        "required": ["outcome", "summary"],
    },
}

HIVE_POST = {
    "name": "hive_post",
    "description": (
        "Post a message on the team board. Mentioning @name wakes or steers that teammate; "
        "using @all shares an update with everyone."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "message": {"type": "string", "description": "Message text for the board or addressee."},
            "to": {
                "type": "string",
                "description": "Addressee handle (@name, coordinator, all, or human only for genuine user decisions).",
            },
            "decision": {
                "type": "boolean",
                "description": "Set true when asking for a blocking decision and pausing for guidance.",
            },
            "resolves": {
                "type": "integer",
                "description": "Message id of an open decision request this post answers.",
            },
            "grant_paths": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Coordinator or owner only: grant additional writable paths to the addressee.",
            },
        },
        "required": ["message"],
    },
}

HIVE_INBOX = {
    "name": "hive_inbox",
    "description": "Read recent messages on the active swarm board.",
    "parameters": {
        "type": "object",
        "properties": {
            "since_seq": {
                "type": "integer",
                "description": "Read messages after this sequence number (pass 0 for full catch-up).",
            },
            "limit": {
                "type": "integer",
                "description": "Maximum number of messages to return (1-25).",
            },
        },
        "required": [],
    },
}

HIVE_SCOPE = {
    "name": "hive_scope",
    "description": "Check team progress, retire or cancel a teammate, open a child scope, or close the swarm.",
    "parameters": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["status", "retire", "cancel", "open", "close"],
                "description": "Scope operation: status, retire, cancel, open, or close.",
            },
            "target": {
                "type": "string",
                "description": "Teammate @name when action is retire or cancel.",
            },
            "goal": {
                "type": "string",
                "description": "Goal statement when opening a scope.",
            },
            "constraints": {
                "type": "string",
                "description": "Key constraints or acceptance expectations when opening a scope.",
            },
            "summary": {
                "type": "string",
                "description": "Brief completion summary when closing a scope.",
            },
        },
        "required": ["action"],
    },
}

HIVE_SPAWN = {
    "name": "hive_spawn",
    "description": (
        "Add a persistent @name teammate (or message an existing one) with a clear brief and scoped paths. "
        "Automatically initializes the swarm on first call."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "name": {
                "type": "string",
                "description": "Short teammate handle, e.g. api, ui, docs, verifier.",
            },
            "role": {
                "type": "string",
                "enum": [
                    "coordinator",
                    "lead",
                    "architect",
                    "strategist",
                    "librarian",
                    "coder",
                    "designer",
                    "documenter",
                    "auditor",
                    "verifier",
                    "refinery",
                    "researcher",
                    "briefer",
                ],
                "description": "Role profile governing write permissions and verification behavior.",
            },
            "brief": {
                "type": "string",
                "description": "Complete self-contained assignment and quality expectations.",
            },
            "paths": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Workspace paths or globs owned by this teammate (disjoint for writers).",
            },
            "read_only": {
                "type": "boolean",
                "description": "Set true to keep this teammate read-only for exploration or audit.",
            },
            "workstream": {
                "type": "string",
                "description": "Logical workstream name for grouping progress.",
            },
            "depends_on": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Teammate @names that must finish before this teammate starts.",
            },
        },
        "required": ["name", "role", "brief"],
    },
}

LEAF_SCHEMAS = (HIVE_SUBMIT,)
COLLAB_SCHEMAS = (HIVE_POST, HIVE_INBOX)
MANAGE_SCHEMAS = (HIVE_SCOPE, HIVE_SPAWN)
ALL_SCHEMAS = (*LEAF_SCHEMAS, *COLLAB_SCHEMAS, *MANAGE_SCHEMAS)
PUBLIC_SCHEMAS = ALL_SCHEMAS

TOOLSET_SCHEMAS = {
    TOOLSET_LEAF: LEAF_SCHEMAS,
    TOOLSET_COLLAB: COLLAB_SCHEMAS,
    TOOLSET_MANAGE: MANAGE_SCHEMAS,
}
