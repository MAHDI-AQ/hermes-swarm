"""Tool schemas for hermes-swarm v11.0 — 5 calm hive_* tools across 3 toolsets."""

from __future__ import annotations

TOOLSET_LEAF = "swarm-leaf"
TOOLSET_COLLAB = "swarm-collab"
TOOLSET_MANAGE = "swarm-manage"

_ATTACHMENT_ITEMS = {
    "anyOf": [
        {"type": "string"},
        {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Workspace or scratch path to image, diff, log, or file."},
                "kind": {
                    "type": "string",
                    "enum": ["image", "screenshot", "visual_diff", "file", "diff", "log", "report", "data"],
                    "description": "Attachment kind.",
                },
                "name": {"type": "string", "description": "Short display label."},
                "caption": {"type": "string", "description": "One-line context or finding note."},
            },
            "required": ["path"],
            "additionalProperties": False,
        },
    ]
}

_ATTACHMENTS_PROP = {
    "type": "array",
    "items": _ATTACHMENT_ITEMS,
    "description": "Screenshots, images, diffs, logs, reports, or file paths (strings or {path, kind, name, caption}).",
}


HIVE_SUBMIT = {
    "name": "hive_submit",
    "description": (
        "Report finished work, a verification verdict, or a blocker for your assigned task. "
        "Do NOT use for mid-task questions or status chatter — use hive_post. "
        "End your turn after submitting so updates can arrive."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "outcome": {
                "type": "string",
                "enum": ["done", "pass", "fail", "blocked", "needs_info"],
                "description": "Builders use 'done' or 'blocked'; reviewers (verifier/auditor/breaker) use 'pass', 'fail', or 'needs_info'.",
            },
            "summary": {
                "type": "string",
                "description": "Concise summary of deliverables, test results, findings, or exact blocker.",
            },
            "target": {
                "type": "string",
                "description": "Reviewers only: @name (or comma-separated '@a,@b') of teammate task(s) being verified.",
            },
            "targets": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Optional list of teammate @names when submitting one verdict across multiple tasks.",
            },
            "files": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Workspace file paths created or modified.",
            },
            "evidence": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Commands run and observed results (e.g. ['pytest -q: 14 passed']).",
            },
            "attachments": _ATTACHMENTS_PROP,
        },
        "required": ["outcome", "summary"],
        "additionalProperties": False,
    },
}

HIVE_POST = {
    "name": "hive_post",
    "description": (
        "Post a message, question, decision, or attachment on the team board. "
        "Mentioning @name wakes or steers that teammate; @all notifies everyone. "
        "Do NOT use as your final task completion report — use hive_submit."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "to": {
                "type": "string",
                "description": "Recipient handle ('@api', 'coordinator', 'all', or 'human' only for genuine user decisions).",
            },
            "message": {
                "type": "string",
                "description": "Clear, self-contained message body for the board or addressee.",
            },
            "attachments": _ATTACHMENTS_PROP,
            "reply_to": {
                "type": "integer",
                "minimum": 1,
                "description": "Optional message seq number this post replies to directly.",
            },
            "thread_id": {
                "type": "string",
                "description": "Optional topic thread slug (e.g. 'auth-contract', 'ui-qa').",
            },
            "channel": {
                "type": "string",
                "description": "Optional channel slug (default 'main').",
            },
            "urgency": {
                "type": "string",
                "enum": ["normal", "high", "blocking"],
                "description": "Message priority hint ('normal', 'high', or 'blocking').",
            },
            "pin": {
                "type": "boolean",
                "description": "Set true to pin an important contract or decision for all teammates.",
            },
            "decision": {
                "type": "boolean",
                "description": "Set true when asking a blocking question and ending your turn for an answer.",
            },
            "resolves": {
                "type": "integer",
                "minimum": 1,
                "description": "Message seq of an open decision request that this reply resolves.",
            },
            "grant_paths": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Coordinator/owner only: grant extra writable workspace paths to a single addressee.",
            },
        },
        "required": ["message"],
        "additionalProperties": False,
    },
}

HIVE_INBOX = {
    "name": "hive_inbox",
    "description": (
        "Read recent or pinned board messages and attachment pointers. "
        "Call on wake-up or before replying to catch up; pass your last seen seq as since_seq."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "since_seq": {
                "type": "integer",
                "minimum": 0,
                "description": "Fetch messages after this sequence number (0 for full catch-up).",
            },
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": 200,
                "description": "Maximum number of messages to return (1-200, default 40).",
            },
            "channel": {
                "type": "string",
                "description": "Optional channel filter (e.g. 'main').",
            },
            "thread_id": {
                "type": "string",
                "description": "Optional topic thread slug filter.",
            },
            "pinned_only": {
                "type": "boolean",
                "description": "Set true to fetch pinned messages only.",
            },
        },
        "required": [],
        "additionalProperties": False,
    },
}

HIVE_SCOPE = {
    "name": "hive_scope",
    "description": (
        "Manage the swarm lifecycle: check status, retire/cancel a teammate, open a nested sub-swarm, or close cleanly. "
        "Do NOT call status in a loop to poll — end your turn to wait for updates."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["status", "retire", "cancel", "open", "close"],
                "description": "retire -> target; cancel -> target or omit/'*' to stop entire swarm; open -> goal; close -> summary.",
            },
            "target": {
                "type": ["string", "null"],
                "description": "Teammate @name for 'retire'/'cancel'; omit or '*' on 'cancel' to cancel the whole swarm.",
            },
            "force": {
                "type": "boolean",
                "description": "Optional on 'close'/'cancel': force shutdown skipping open or failed tasks.",
            },
            "domain": {
                "type": "string",
                "enum": ["auto", "software", "research", "planning", "design", "writing", "ops"],
                "description": "Optional domain preset on 'open' (auto-detected if omitted).",
            },
            "goal": {
                "type": "string",
                "description": "Goal statement when action is 'open'.",
            },
            "constraints": {
                "type": "string",
                "description": "Key constraints or acceptance criteria when action is 'open'.",
            },
            "summary": {
                "type": "string",
                "description": "Verified executive summary when action is 'close' (or reason when retiring).",
            },
            "attachments": _ATTACHMENTS_PROP,
            "parent_scope_id": {
                "type": "string",
                "description": "Optional parent scope id when opening a nested sub-swarm.",
            },
            "parent_step_id": {
                "type": "integer",
                "minimum": 1,
                "description": "Optional parent task index when delegating a nested sub-swarm.",
            },
        },
        "required": ["action"],
        "additionalProperties": False,
    },
}

HIVE_SPAWN = {
    "name": "hive_spawn",
    "description": (
        "Add a persistent @name teammate (or assign follow-up work to an existing one) with owned paths. "
        "Initializes the swarm automatically on first call. Use hive_post instead for quick questions."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "name": {
                "type": "string",
                "description": "Short unique teammate handle (e.g. 'api', 'ui', 'verifier', 'breaker').",
            },
            "role": {
                "type": "string",
                "enum": [
                    "coordinator",
                    "lead",
                    "architect",
                    "strategist",
                    "planner",
                    "librarian",
                    "coder",
                    "designer",
                    "documenter",
                    "auditor",
                    "verifier",
                    "breaker",
                    "refinery",
                    "researcher",
                    "briefer",
                    "secretary",
                    "chore",
                    "analyst",
                ],
                "description": (
                    "Capability profile — builders (edit owned paths): coder, designer, documenter, refinery; "
                    "QA (read-only/blinded): verifier, auditor, breaker; research/analysis: researcher, librarian, briefer, analyst; "
                    "coordination/support: coordinator, lead, architect, strategist, planner, secretary, chore."
                ),
            },
            "step_id": {
                "type": "integer",
                "minimum": 1,
                "description": "Optional existing step_id to retry, resume, or reassign cleanly.",
            },
            "brief": {
                "type": "string",
                "description": "Self-contained assignment, verification commands to run, and acceptance criteria.",
            },
            "paths": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Disjoint workspace paths or globs owned by this writer (leave empty or read_only=true for QA/research).",
            },
            "read_only": {
                "type": "boolean",
                "description": "Set true to prevent workspace file edits (recommended for research, review, or racing).",
            },
            "workstream": {
                "type": "string",
                "description": "Logical workstream label for grouping progress (e.g. 'backend', 'ui').",
            },
            "depends_on": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Teammate @names that must finish first (queues cleanly and auto-launches when ready).",
            },
            "race_group": {
                "type": "string",
                "description": "Optional parallel race group for read-only explorers/debuggers; first verified result cancels siblings.",
            },
        },
        "required": ["name", "role", "brief"],
        "additionalProperties": False,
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
