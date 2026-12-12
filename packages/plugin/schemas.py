"""Tool schemas for hermes-swarm v22.0 — 9 orthogonal hive_* tools across 3 toolsets."""

from __future__ import annotations

TOOLSET_LEAF = "swarm-leaf"
TOOLSET_COLLAB = "swarm-collab"
TOOLSET_MANAGE = "swarm-manage"

_ATTACHMENT_ITEMS = {
    "anyOf": [
        {"type": "string"},
        {"type": "integer", "minimum": 1},
        {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "kind": {
                    "type": "string",
                    "enum": ["image", "screenshot", "visual_diff", "file", "diff", "log", "report", "data"],
                },
                "name": {"type": "string"},
                "caption": {"type": "string"},
            },
            "required": ["path"],
        },
    ]
}

_ATTACHMENTS_PROP = {
    "type": "array",
    "items": _ATTACHMENT_ITEMS,
    "description": "Files/images/logs (paths, IDs, or {path,kind,name}).",
}

_STRUCTURED_VERDICT_PROPS = {
    "verdict_data": {"type": "object", "description": "Verdict ({target, status, falsifier, gaps})."},
    "checks": {"type": "array", "items": {"type": "object"}, "description": "Checks [{cmd, exit_code, output_summary}]."},
    "artifacts_produced": {"type": "array", "items": {"type": "string"}, "description": "Produced artifact refs."},
    "structured_output": {"type": "object", "description": "Output for contract_schema."},
    "contract_schema": {"type": "object", "description": "Output contract schema."},
    "required_fields": {"type": "array", "items": {"type": "string"}, "description": "Required fields."},
}


HIVE_SUBMIT = {
    "name": "hive_submit",
    "description": "Report completion, verdict, or blocker (not chatter; use hive_post). End turn.",
    "parameters": {
        "type": "object",
        "properties": {
            "outcome": {
                "type": "string",
                "enum": ["done", "pass", "fail", "blocked", "needs_info"],
                "description": "Builders: done/blocked; judges: pass/fail/needs_info.",
            },
            "step_id": {"type": "integer", "minimum": 1},
            "summary": {"type": "string", "description": "Results or blocker."},
            "target": {"type": "string", "description": "Judges: target @name(s)."},
            "targets": {"type": "array", "items": {"type": "string"}},
            "files": {"type": "array", "items": {"type": "string"}, "description": "Modified paths."},
            "evidence": {"type": "array", "items": {"type": "string"}, "description": "Check commands and results."},
            "attachments": _ATTACHMENTS_PROP,
            "claims": {"type": "array", "items": {"type": "object"}, "description": "Claims [{text, source}]."},
            **_STRUCTURED_VERDICT_PROPS,
        },
        "required": [],
    },
}

HIVE_POST = {
    "name": "hive_post",
    "description": (
        "Post a message, question, decision, or attachment; @name wakes a teammate, @all broadcasts. "
        "Use hive_submit to finish."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "to": {"type": "string", "description": "Recipient ('@api', '@parent', 'all', 'human')."},
            "message": {"type": "string"},
            "kind": {"type": "string", "enum": ["info", "need_decision", "verdict", "steer"]},
            "attachments": _ATTACHMENTS_PROP,
            "reply_to": {"type": "integer", "minimum": 1},
            "thread_id": {"type": "string"},
            "channel": {"type": "string", "description": "Channel slug (default 'main')."},
            "urgency": {"type": "string", "enum": ["normal", "high", "blocking"]},
            "pin": {"type": "boolean"},
            "decision": {"type": "boolean", "description": "True for blocking questions."},
            "resolves": {"type": "integer", "minimum": 1, "description": "Decision seq resolved."},
            "grant_paths": {"type": "array", "items": {"type": "string"}, "description": "Coordinator: grant writable paths."},
        },
        "required": [],
    },
}

HIVE_INBOX = {
    "name": "hive_inbox",
    "description": "Read board messages and attachment pointers; pass the last seen seq.",
    "parameters": {
        "type": "object",
        "properties": {
            "since_seq": {"type": "integer", "minimum": 0, "description": "Fetch after this seq (0 for catch-up)."},
            "before_seq": {"type": "integer", "minimum": 1, "description": "Fetch before this seq (reverse paging)."},
            "limit": {"type": "integer", "minimum": 1, "description": "Max messages (default 40)."},
            "channel": {"type": "string"},
            "thread_id": {"type": "string"},
            "pinned_only": {"type": "boolean"},
            "kinds": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Filter kinds (info, steer, verdict, need_decision).",
            },
            "from_member": {"type": "string", "description": "Filter sender @name or session."},
            "max_chars": {"type": "integer", "minimum": 200, "description": "Char budget (default 8000)."},
            "compact": {"type": "boolean", "description": "Compact previews/clipping (default true; false for full bodies)."},
            "advance": {"type": "boolean", "description": "Advance read cursor (default true)."},
        },
        "required": [],
    },
}

HIVE_MEMORY = {
    "name": "hive_memory",
    "description": "Query, record, verify, or retract shared facts on the blackboard.",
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
            "key": {"type": "string"},
            "value": {"description": "Fact value for 'put'."},
            "kind": {
                "type": "string",
                "enum": ["env", "port", "schema", "contract", "cmd", "decision", "artifact", "convention"],
            },
            "namespace": {"type": "string"},
            "confidence": {"type": "number", "minimum": 0.0, "maximum": 1.0},
            "min_confidence": {"type": "number", "minimum": 0.0, "maximum": 1.0},
            "evidence_ref": {"type": "string"},
            "project_key": {"type": "string"},
            "fact_id": {"type": "integer", "minimum": 1},
            "verdict": {"type": "string", "enum": ["confirmed", "disputed"]},
            "reason": {"type": "string"},
            "since_id": {"type": "integer", "minimum": 0},
            "query": {"type": "string"},
            "max_tokens": {"type": "integer", "minimum": 100},
            "limit": {"type": "integer", "minimum": 1},
        },
        "required": [],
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
            "scope_id": {"type": "string", "description": "Optional scope within the same swarm tree for list/fetch/slice."},
            "kind": {
                "type": "string",
                "enum": ["diff", "screenshot", "image", "visual_diff", "report", "table", "log", "file", "data"],
            },
            "name": {"type": "string", "description": "Artifact name for publish/fetch/slice/annotate."},
            "uri": {"type": "string", "description": "Artifact URI for fetch/slice/annotate."},
            "version": {"type": "integer", "minimum": 1, "description": "Version for name lookup."},
            "path": {"type": "string"},
            "content": {"type": "string"},
            "artifact_id": {"type": "integer", "minimum": 1},
            "start_line": {"type": "integer", "minimum": 1},
            "end_line": {"type": "integer", "minimum": 1},
            "line_start": {"type": "integer", "minimum": 1},
            "line_end": {"type": "integer", "minimum": 1},
            "annotations_limit": {"type": "integer", "minimum": 0, "description": "Max annotations (default 20)."},
            "severity": {"type": "string", "enum": ["blocker", "nit"]},
            "anchor": {"type": "string"},
            "body": {"type": "string"},
            "limit": {"type": "integer", "minimum": 1},
        },
        "required": ["action"],
    },
}

_STEP_ITEM_PROPS = {
    "name": {"type": "string"},
    "objective": {"type": "string"},
    "role": {"type": "string"},
    "paths": {"type": "array", "items": {"type": "string"}},
    "depends_on": {"type": "array", "items": {"type": "string"}},
    "workstream": {"type": "string"},
    "read_only": {"type": "boolean"},
    "acceptance_cmd": {"type": "string"},
    "contract_schema": {"type": "object"},
    "required_fields": {"type": "array", "items": {"type": "string"}},
}

_STEP_ITEM_SCHEMA = {"type": "object", "properties": _STEP_ITEM_PROPS, "required": ["name", "objective"]}

HIVE_TASK = {
    "name": "hive_task",
    "description": "DAG view, claim/plan/split/cancel/reparent/skip/requeue, leases, checkpoint.",
    "parameters": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": [
                    "dag", "claim", "split", "plan_steps", "cancel", "reparent",
                    "skip", "requeue", "lease", "checkpoint", "adopt_winner",
                ],
            },
            "filter": {"type": "string", "enum": ["ready", "mine", "all"]},
            "task": {"type": "string", "description": "Task @name or step ID."},
            "step_id": {"type": "integer", "minimum": 1},
            "role": {"type": "string"},
            "paths": {"type": "array", "items": {"type": "string"}},
            "subtasks": {
                "type": "array",
                "items": _STEP_ITEM_SCHEMA,
                "description": "Steps for 'split' or 'plan_steps'.",
            },
            "steps": {
                "type": "array",
                "items": _STEP_ITEM_SCHEMA,
                "description": "Alias for subtasks.",
            },
            "depends_on": {"type": "array", "items": {"type": "string"}, "description": "Prerequisites for 'reparent'."},
            "reason": {"type": "string"},
            "op": {
                "type": "string",
                "enum": ["renew", "release", "transfer", "history", "wait_status", "wait_cancel"],
                "description": "Lease op: 'wait_status' lists parked claim waits; 'wait_cancel' withdraws them.",
            },
            "all": {"type": "boolean", "description": "op='release': release all leases."},
            "to": {"type": "string"},
            "ttl_s": {"type": "integer", "minimum": 30},
            "wait_on_conflict": {
                "type": "boolean",
                "description": (
                    "On 'claim'/'renew': park instead of erroring on conflict; wake with the lease "
                    "auto-acquired when released (default true for claim)."
                ),
            },
            "wait_timeout_s": {
                "type": "integer",
                "minimum": 5,
                "maximum": 1800,
                "description": "Deadline (s) for a parked claim wait before it expires.",
            },
            "summary": {"type": "string"},
            "files": {"type": "array", "items": {"type": "string"}},
            "edges": {"type": "array", "items": {"type": "object"}},
            "subscribe_facts": {"type": "array", "items": {"type": "string"}},
            "race_group": {"type": "string"},
            "winner_step_id": {"type": "integer", "minimum": 1},
            "limit": {"type": "integer", "minimum": 1},
        },
        "required": ["action"],
    },
}

HIVE_REVIEW = {
    "name": "hive_review",
    "description": "Structured peer reviews: blinded voting, change requests, quorum convergence.",
    "parameters": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["open", "critique", "vote", "resolve", "status"]},
            "review_id": {"type": "integer", "minimum": 1},
            "artifact_ref": {"type": "string"},
            "reviewers": {"type": "array", "items": {"type": "string"}},
            "rubric": {"type": "array", "items": {"type": "string"}},
            "quorum_mode": {"type": "string", "enum": ["majority", "super", "unanimous"]},
            "min_votes": {"type": "integer", "minimum": 1},
            "blind": {"type": "boolean"},
            "ab_swap": {"type": "boolean"},
            "max_rounds": {"type": "integer", "minimum": 1},
            "decision": {"type": "string", "enum": ["approve", "request_changes", "abstain"]},
            "severity": {"type": "string", "enum": ["blocker", "nit"]},
            "target": {"type": "string"},
            "body": {"type": "string"},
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
                    "ack_root_changes", "history", "inspect_archive",
                ],
            },
            "target": {
                "type": ["string", "null"],
                "description": "Single lane/role selector (alias of targets[0]).",
            },
            "repo": {
                "type": "string",
                "enum": ["current", "all"],
                "description": "'history' scope: this repository (default) or every repository.",
            },
            "query": {"type": "string", "description": "Substring filter on goal, repo or swarm id for 'history'."},
            "mine_only": {"type": "boolean", "description": "Only swarms opened by this session ('history')."},
            "pinned": {"type": "boolean", "description": "Filter ('history') or set an archived swarm's pin flag."},
            "target_swarm_id": {"type": "string", "description": "Archived root swarm for 'inspect_archive'."},
            "repo_mode": {
                "type": "string",
                "enum": ["attach", "queue", "isolated_branch"],
                "description": "Answer to a repo_collision: 'attach' shares the live repo, 'queue' waits, 'isolated_branch' opens its own branch.",
            },
            "from_seq": {"type": "integer", "minimum": 0},
            "steer_note": {"type": "string"},
            "targets": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Lanes for 'ack_root_changes': role names or session ids; clears only their project_root_escape latches.",
            },
            "force": {"type": "boolean"},
            "compact": {"type": "boolean", "description": "Counts only on 'status' (auto when >12 members or >20 steps)."},
            "limit": {"type": "integer", "minimum": 0, "description": "Max steps/members on 'status' (50 default; 0=all)."},
            "include_vision": {"type": "boolean"},
            "include_messages": {"type": "boolean"},
            "include_children": {"type": "boolean", "description": "Also reopen closed child pods."},
            "include_claim_history": {"type": "boolean", "description": "Include lease audit trail."},
            "record_globs": {"description": "Record-write globs on 'open'."},
            "tree_cap": {"type": "integer", "minimum": 0, "description": "Live tree member cap (0 = unlimited)."},
            "domain": {"type": "string", "enum": ["auto", "software", "research", "planning", "design", "writing", "ops"]},
            "domain_pack": {"type": "string"},
            "approval_id": {"type": "integer", "minimum": 1},
            "status": {"type": "string", "enum": ["approved", "rejected", "pending"]},
            "reason": {"type": "string"},
            "campaign_id": {"type": "string"},
            "goal": {"type": "string"},
            "profile": {
                "type": "string",
                "description": "Seat preset for 'launch' (P3…P128) or 'auto' to size the team from the goal; omit to use config.yaml.",
            },
            "auto_team": {
                "type": "boolean",
                "description": "'launch': plan the initial DAG from the preset and dispatch turn 1 in the same call (default true).",
            },
            "converging": {
                "type": "boolean",
                "description": "'resize': force the convergence pass so surplus idle lanes park or retire.",
            },
            "apply": {
                "type": "boolean",
                "description": "'resize': apply promotion/retrenchment (default true); false is a dry run.",
            },
            "constraints": {"type": "string"},
            "summary": {"type": "string"},
            "attachments": _ATTACHMENTS_PROP,
            "parent_scope_id": {"type": "string"},
            "parent_step_id": {"type": "integer", "minimum": 1},
            "scope_id": {"type": "string"},
            "mode": {"type": "string", "enum": ["bounded", "metric", "overnight"]},
            "max_epochs": {"type": "integer", "minimum": 0},
            "max_cost_usd": {"type": "number", "minimum": 0},
            "target_metric": {"type": "object"},
            "backlog_items": {"type": "array", "items": {"type": "string"}},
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
    "name": {"type": "string"},
    "role": {"type": "string", "enum": _ROLES_ENUM},
    "brief": {"type": "string"},
    "paths": {"type": "array", "items": {"type": "string"}},
    "workstream": {"type": "string"},
    "read_only": {"type": "boolean"},
    "depends_on": {"type": "array", "items": {"type": "string"}},
    "model_tier": {"type": "string"},
    "acceptance_cmd": {"type": "string"},
    "step_id": {"type": "integer", "minimum": 1},
    "max_attempts": {"type": "integer", "minimum": 1},
    "contract_schema": {"type": "object"},
    "isolation": {"type": "string", "enum": ["auto", "worktree", "shared_claims"]},
    "fresh": {"type": "boolean"},
    "allow_dep_install": {"type": "boolean"},
    "required_fields": {"type": "array", "items": {"type": "string"}},
}

HIVE_SPAWN = {
    "name": "hive_spawn",
    "description": (
        "Add a persistent @name teammate (or batch via workers=[...]) with owned paths. "
        "Primary spawns @coordinator first; a P3 pocket may dispatch its one specialist."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "role": {"type": "string", "enum": _ROLES_ENUM},
            "step_id": {"type": "integer", "minimum": 1},
            "brief": {"type": "string"},
            "paths": {"type": "array", "items": {"type": "string"}},
            "read_only": {"type": "boolean"},
            "workstream": {"type": "string"},
            "depends_on": {"type": "array", "items": {"type": "string"}},
            "model_tier": {"type": "string"},
            "acceptance_cmd": {"type": "string"},
            "max_attempts": {"type": "integer", "minimum": 1},
            "contract_schema": {"type": "object"},
            "isolation": {"type": "string", "enum": ["auto", "worktree", "shared_claims"]},
            "fresh": {"type": "boolean", "description": "Fresh session instead of warm-reviving a retired lane."},
            "allow_dep_install": {"type": "boolean", "description": "Skip shared dep junctioning so lane can install packages."},
            "required_fields": {"type": "array", "items": {"type": "string"}},
            "race_group": {"type": "string"},
            "workers": {
                "type": "array",
                "description": "Batch launch any number of workers.",
                "items": {
                    "type": "object",
                    "properties": _WORKER_ITEM_PROPS,
                    "required": ["name", "role", "brief"],
                },
            },
            "scope_id": {"type": "string"},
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
