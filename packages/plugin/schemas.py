"""Tool schemas for hermes-swarm v12.0 — 9 orthogonal hive_* tools across 3 toolsets."""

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
                "description": (
                    "Builders, writers, and researchers use 'done' or 'blocked'; "
                    "reviewers (verifier, auditor, breaker, critic) use 'pass', 'fail', or 'needs_info'."
                ),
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
        "required": ["summary"],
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
        "required": [],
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
    },
}

HIVE_MEMORY = {
    "name": "hive_memory",
    "description": (
        "Read, record, verify, or retract verified project facts on the shared blackboard "
        "(paths, ports, schemas, contracts, test commands, conventions) to avoid duplicate discovery."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": [
                    "query", "put", "verify", "retract",
                    "list", "get", "read", "search", "set", "add", "store", "write", "delete", "remove",
                ],
                "description": (
                    "query (default; aliases list/get/read/search) -> read facts; put (set/add/store/write) -> key+value; "
                    "verify -> confirm/dispute fact_id; retract (delete/remove) -> retire fact_id."
                ),
            },
            "key": {
                "type": "string",
                "description": "Short fact key for 'put' (e.g. 'test_cmd', 'api_port', 'schema_v12').",
            },
            "value": {
                "description": "Verified fact value for 'put' (text or any JSON value).",
            },
            "kind": {
                "type": "string",
                "enum": ["env", "port", "schema", "contract", "cmd", "decision", "artifact", "convention"],
                "description": "Fact category.",
            },
            "namespace": {
                "type": "string",
                "description": "Optional namespace (default 'workspace').",
            },
            "confidence": {
                "type": "number",
                "minimum": 0.0,
                "maximum": 1.0,
                "description": "Fact confidence 0.0-1.0 for 'put' (default 0.8).",
            },
            "min_confidence": {
                "type": "number",
                "minimum": 0.0,
                "maximum": 1.0,
                "description": "Minimum confidence filter on 'query'.",
            },
            "evidence_ref": {
                "type": "string",
                "description": "Command, path, artifact ID, or seq backing this fact.",
            },
            "project_key": {
                "type": "string",
                "description": "Optional cross-swarm project identifier for recall or persistence.",
            },
            "fact_id": {
                "type": "integer",
                "minimum": 1,
                "description": "Fact ID for 'verify', 'retract', or superseding on 'put'.",
            },
            "verdict": {
                "type": "string",
                "enum": ["confirmed", "disputed"],
                "description": "Verification outcome for action='verify'.",
            },
            "reason": {
                "type": "string",
                "description": "Reason when retracting a stale fact.",
            },
            "since_id": {
                "type": "integer",
                "minimum": 0,
                "description": "Fetch facts newer than this ID on 'query'.",
            },
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": 100,
                "description": "Maximum facts to return on 'query' (default 50).",
            },
        },
        "required": [],
    },
}

HIVE_ARTIFACT = {
    "name": "hive_artifact",
    "description": (
        "Publish, list, fetch, line-slice, or annotate versioned diffs, screenshots, reports, tables, and logs "
        "by compact handle instead of pasting large raw payloads in messages."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["publish", "list", "fetch", "slice", "annotate"],
                "description": "publish -> path/content; list -> browse handles; fetch -> metadata/content; slice -> line range; annotate -> review note.",
            },
            "kind": {
                "type": "string",
                "enum": ["diff", "screenshot", "image", "visual_diff", "report", "table", "log", "file", "data"],
                "description": "Artifact kind for 'publish' or filter on 'list'.",
            },
            "name": {
                "type": "string",
                "description": "Clean artifact filename or label (no hashes).",
            },
            "path": {
                "type": "string",
                "description": "Workspace or scratch path to publish.",
            },
            "content": {
                "type": "string",
                "description": "Inline text, diff, CSV, or report body for 'publish' when no path is given.",
            },
            "artifact_id": {
                "type": "integer",
                "minimum": 1,
                "description": "Artifact ID for 'fetch', 'slice', or 'annotate'.",
            },
            "start_line": {
                "type": "integer",
                "minimum": 1,
                "description": "1-based start line for action='slice'.",
            },
            "end_line": {
                "type": "integer",
                "minimum": 1,
                "description": "Inclusive end line for action='slice'.",
            },
            "severity": {
                "type": "string",
                "enum": ["blocker", "nit"],
                "description": "Annotation severity for action='annotate'.",
            },
            "anchor": {
                "type": "string",
                "description": "Optional location anchor for 'annotate' (e.g. 'L42-L58' or 'bbox:10,20,300,120').",
            },
            "body": {
                "type": "string",
                "description": "One-line summary for 'publish' or review comment for 'annotate'.",
            },
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": 100,
                "description": "Maximum artifacts to return on 'list' (default 30).",
            },
        },
        "required": ["action"],
    },
}

HIVE_TASK = {
    "name": "hive_task",
    "description": (
        "Inspect the task DAG, self-claim an unblocked task, split a task into subtasks, "
        "transfer or release file leases, or record a non-terminal progress checkpoint."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["dag", "claim", "split", "lease", "checkpoint"],
                "description": "dag -> list tasks; claim -> take ready task; split -> add subtasks; lease -> transfer/release/renew paths; checkpoint -> save progress.",
            },
            "filter": {
                "type": "string",
                "enum": ["ready", "mine", "all"],
                "description": "Filter for action='dag' (default 'all').",
            },
            "task": {
                "type": "string",
                "description": "Target task @name or ID for 'claim', 'split', or 'checkpoint' (defaults to your current task).",
            },
            "role": {
                "type": "string",
                "description": "Optional role filter when claiming the next ready task.",
            },
            "paths": {
                "type": "array",
                "items": {"type": "string"},
                "description": "File paths or globs for 'claim' or 'lease'.",
            },
            "subtasks": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string", "description": "Short unique subtask handle."},
                        "objective": {"type": "string", "description": "Self-contained subtask brief."},
                        "role": {"type": "string", "description": "Optional specialist role."},
                        "paths": {"type": "array", "items": {"type": "string"}},
                        "depends_on": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": ["name", "objective"],
                },
                "description": "Subtasks to append under the parent task for action='split'.",
            },
            "op": {
                "type": "string",
                "enum": ["renew", "release", "transfer"],
                "description": "Lease operation for action='lease'.",
            },
            "to": {
                "type": "string",
                "description": "Recipient teammate @name for lease op='transfer'.",
            },
            "ttl_s": {
                "type": "integer",
                "minimum": 30,
                "maximum": 3600,
                "description": "Lease duration in seconds (30-3600).",
            },
            "summary": {
                "type": "string",
                "description": "Checkpoint progress summary.",
            },
            "files": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Files touched so far for 'checkpoint'.",
            },
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": 100,
                "description": "Maximum DAG nodes to return on 'dag'.",
            },
        },
        "required": ["action"],
    },
}

HIVE_REVIEW = {
    "name": "hive_review",
    "description": (
        "Run structured peer reviews with blinded voting, change requests, and quorum convergence "
        "(open, critique, vote, resolve, or check status)."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["open", "critique", "vote", "resolve", "status"],
                "description": "open -> start review; critique -> raise blocker/nit CR; vote -> cast decision; resolve -> close CRs; status -> inspect state.",
            },
            "review_id": {
                "type": "integer",
                "minimum": 1,
                "description": "Review ID for 'critique', 'vote', 'resolve', or 'status'.",
            },
            "artifact_ref": {
                "type": "string",
                "description": "Artifact handle, path, or @name under review on 'open'.",
            },
            "reviewers": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Reviewer @names or role tags on 'open'.",
            },
            "rubric": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Short evaluation criteria lines on 'open'.",
            },
            "quorum_mode": {
                "type": "string",
                "enum": ["majority", "super", "unanimous"],
                "description": "Quorum rule on 'open' (default 'majority').",
            },
            "min_votes": {
                "type": "integer",
                "minimum": 1,
                "maximum": 16,
                "description": "Minimum votes required before converging on 'open'.",
            },
            "blind": {
                "type": "boolean",
                "description": "Seal peer votes until quorum submits (default true).",
            },
            "max_rounds": {
                "type": "integer",
                "minimum": 1,
                "maximum": 5,
                "description": "Maximum critique rounds before escalating deadlocks (default 2).",
            },
            "decision": {
                "type": "string",
                "enum": ["approve", "request_changes", "abstain"],
                "description": "Vote decision for action='vote'.",
            },
            "severity": {
                "type": "string",
                "enum": ["blocker", "nit"],
                "description": "Change request severity for action='critique'.",
            },
            "target": {
                "type": "string",
                "description": "Target file/section for 'critique' or CR ref for 'resolve'.",
            },
            "body": {
                "type": "string",
                "description": "Critique finding, vote rationale, or resolution summary.",
            },
        },
        "required": ["action"],
    },
}

HIVE_SCOPE = {
    "name": "hive_scope",
    "description": (
        "Manage the swarm lifecycle: check status, retire or cancel a teammate, open a nested @lead sub-swarm via "
        "parent_scope_id, close cleanly, or reopen a closed root swarm for Primary pushback. "
        "Do NOT call status in a loop to poll — end your turn to wait for updates."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["status", "retire", "cancel", "open", "close", "reopen"],
                "description": (
                    "status; retire/cancel -> target; open -> goal (parent_scope_id for @coordinator nested @lead sub-swarms); "
                    "close -> summary; reopen -> reopen closed root scope for Primary pushback."
                ),
            },
            "target": {
                "type": ["string", "null"],
                "description": "Teammate @name for 'retire'/'cancel'; omit or '*' on 'cancel' to stop the whole swarm.",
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
                "description": "Verified executive summary when action is 'close' (or reason when retiring or reopening).",
            },
            "attachments": _ATTACHMENTS_PROP,
            "parent_scope_id": {
                "type": "string",
                "description": "Parent swarm id for @coordinator delegating nested @lead sub-swarms.",
            },
            "parent_step_id": {
                "type": "integer",
                "minimum": 1,
                "description": "Optional parent task id when delegating a nested sub-swarm.",
            },
            "scope_id": {
                "type": "string",
                "description": "Optional swarm id to act on (e.g. a nested sub-swarm); defaults to your current swarm.",
            },
        },
        "required": ["action"],
    },
}

HIVE_SPAWN = {
    "name": "hive_spawn",
    "description": (
        "Add a persistent @name teammate (or assign follow-up work to an existing one) with owned paths. "
        "Primary launches role='coordinator' first at swarm start; @coordinator spawns and steers specialists "
        "and Coordinator Helpers (lead sub-swarms, planner, secretary), launching a whole wave in one call via workers=[...]. "
        "Use hive_post instead for quick questions."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "name": {
                "type": "string",
                "description": "Short unique teammate handle (e.g. 'coordinator', 'api', 'ui', 'verifier', 'debugger').",
            },
            "role": {
                "type": "string",
                "enum": [
                    "coordinator",
                    "lead",
                    "planner",
                    "secretary",
                    "coder",
                    "architect",
                    "debugger",
                    "security",
                    "perf",
                    "devops",
                    "refinery",
                    "verifier",
                    "auditor",
                    "breaker",
                    "critic",
                    "researcher",
                    "librarian",
                    "briefer",
                    "analyst",
                    "strategist",
                    "synthesizer",
                    "designer",
                    "documenter",
                    "editor",
                    "chore",
                ],
                "description": (
                    "Capability profile — root lead: coordinator; coordinator helpers: lead (sub-swarm), planner, secretary; "
                    "refinery integrates patches; QA/review: verifier, auditor, breaker, critic; the rest are specialists."
                ),
            },
            "step_id": {
                "type": "integer",
                "minimum": 1,
                "description": "Optional existing task ID to retry, resume, or reassign cleanly.",
            },
            "brief": {
                "type": "string",
                "description": "Self-contained assignment, verification checks to run, and acceptance criteria.",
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
            "workers": {
                "type": "array",
                "description": "Batch mode: launch several teammates in one call; each item takes name, role, brief, and optional paths/workstream/read_only/depends_on.",
                "items": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string"},
                        "role": {"type": "string"},
                        "brief": {"type": "string"},
                    },
                    "required": ["name", "role", "brief"],
                },
            },
            "scope_id": {
                "type": "string",
                "description": "Optional swarm id (e.g. a nested sub-swarm you lead); defaults to your current swarm.",
            },
        },
        "required": [],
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
