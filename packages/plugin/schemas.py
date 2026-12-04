"""Tool schemas — what the LLM reads to decide when to call the bus tools."""


def _limited(desc: str) -> str:
    return desc


SWARM_POST = {
    "name": "swarm_post",
    "description": _limited(
        "Send a message on the in-session swarm bus so sibling subagents working in the same "
        "session can cooperate. Use for findings a sibling needs, questions to the group, "
        "progress worth sharing, decisions needing the parent, or completion notices. Kinds: "
        "directive, question, finding, progress, need_decision, task_done, ack. "
        "Only visible inside the current swarm room; the session's agents receive it via "
        "swarm_inbox. Keep the body short (2000 chars max)."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "kind": {
                "type": "string",
                "description": "Message kind: directive, question, finding, progress, need_decision, task_done, ack.",
            },
            "subject": {"type": "string", "description": "Short subject line (140 chars max)."},
            "body": {"type": "string", "description": "Message body, markdown-safe (2000 chars max)."},
            "to": {
                "type": "string",
                "description": (
                    "Optional addressee. Every member is a peer of every other, so any name works: "
                    "a member's lane name ('backend'), 'coordinator' (the elected one), 'primary' "
                    "(the chat session), a session id or its last 8 chars, or 'all' to broadcast. "
                    "A leaf may only address its own parent, the coordinator and the primary."
                ),
            },
        },
        "required": ["kind", "body"],
    },
}

SWARM_INBOX = {
    "name": "swarm_inbox",
    "description": _limited(
        "Read new swarm-bus messages addressed to you (broadcasts plus messages directed at "
        "your child session). Call after a mail notice, or poll occasionally during long work. "
        "Reading marks them read; already-read messages are not returned again."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "limit": {
                "type": "integer",
                "description": "Max messages to return (1-50, default 20).",
            },
        },
    },
}

SWARM_BOARD = {
    "name": "swarm_board",
    "description": _limited(
        "Shared blackboard notes for the swarm: set a key (a decision, a path, a result) so "
        "siblings and the parent can read it with get/list, without passing it through "
        "messages. Values up to 4000 chars. Keys are namespaced to the current swarm."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "description": "One of: set, get, list."},
            "key": {"type": "string", "description": "Note key (required for set and get)."},
            "value": {"type": "string", "description": "Note value (required for set, 4000 chars max)."},
        },
        "required": ["action"],
    },
}

SWARM_CLAIM = {
    "name": "swarm_claim",
    "description": _limited(
        "Claim exclusive work on an item (a file, a task id, a zone) so two siblings do not "
        "duplicate or clobber each other; release it when done. Claims expire automatically "
        "(default 600 s, max 3600 s). A claim held by someone else returns ok:false with the "
        "holder's id — wait or pick another item."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "description": "One of: claim, release, list."},
            "item": {"type": "string", "description": "Item to claim or release (required for claim and release)."},
            "ttl": {
                "type": "integer",
                "description": "Claim lifetime in seconds for claim (default 600, max 3600).",
            },
        },
        "required": ["action"],
    },
}

SWARM_STATUS = {
    "name": "swarm_status",
    "description": _limited(
        "Digest of the current swarm: the primary's children (peers, one of them the elected "
        "coordinator) and their leaves, each with role, lifecycle state and unread count; the "
        "budget({children_max, active, leaves, free}) so you can see the 5-child ceiling before "
        "spawning; the spawn plan, recent message subjects, open claims and blackboard keys. "
        "Call when joining mid-run or before spawning anything."
    ),
    "parameters": {"type": "object", "properties": {}},
}

SWARM_REGISTER = {
    "name": "swarm_register",
    "description": _limited(
        "Hold a slot on the swarm board for the child you are about to spawn, and get back the "
        "delegate_context block to pass unchanged to delegate_task. The caller must be the "
        "primary or the coordinator: the primary registers the wave's coordinator (its first "
        "registration is the coordinator by default), the coordinator registers specialists. "
        "A specialist is refused — delegation depth is exactly 2. Nothing is spawned here."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "role": {
                "type": "string",
                "enum": ["coordinator", "specialist", "engineer", "leaf"],
                "description": (
                    "Topology role. From the primary: 'coordinator' (plans and closes the wave) or "
                    "'specialist' (one lane; 'engineer' is an alias) — both are direct children, so "
                    "both are peers. From a peer: 'leaf' (one helper one level down; the role is "
                    "forced to leaf there). A lane label is accepted as a member's name."
                ),
            },
            "name": {
                "type": "string",
                "description": "Optional lane label for the member, e.g. backend, tester, docs.",
            },
            "goal": {"type": "string", "description": "What this member must accomplish (1000 chars max)."},
            "brief": {
                "type": "string",
                "description": "Optional extra context appended to the child's delegate_context (4000 chars max).",
            },
        },
        "required": ["role", "goal"],
    },
}

SWARM_MEMBERS = {
    "name": "swarm_members",
    "description": _limited(
        "Roster of the current swarm: each member's role, lifecycle state "
        "(active/idle/sleeping/retired), subagent id, parent session, unread count and last-seen "
        "age, plus the budget. ``roster`` also lists slots still waiting for a child; ``members`` "
        "holds only sessions that exist. An idle peer is still a member: wake it rather than "
        "spawning a replacement."
    ),
    "parameters": {"type": "object", "properties": {}},
}


SWARM_RETIRE = {
    "name": "swarm_retire",
    "description": _limited(
        "Release a member's slot for good: it becomes 'retired', its spawn slot closes and it "
        "can no longer be woken or addressed. Use it when a lane is abandoned or a failed child "
        "will never return — not for a member that merely finished (that one is 'idle' and can "
        "be woken with swarm_wake). The primary cannot be retired."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "member": {
                "type": "string",
                "description": "Member lane name or session id (last 8 chars accepted).",
            },
            "reason": {"type": "string", "description": "Optional one-line reason for the record."},
        },
        "required": ["member"],
    },
}

SWARM_WAKE = {
    "name": "swarm_wake",
    "description": _limited(
        "Wake a finished peer instead of spawning a replacement. It does NOT spawn: it returns "
        "the exact call to make — delegate_task(action='continue', subagent_id=..., message=...) "
        "— and refuses with the reason when the member is retired, is the primary, or has no "
        "subagent id on record. Waking keeps the 5-child budget intact."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "member": {
                "type": "string",
                "description": "Member lane name or session id (last 8 chars accepted).",
            },
            "message": {
                "type": "string",
                "description": (
                    "What to tell it (1000 chars max). Default: read swarm_inbox and continue "
                    "the lane."
                ),
            },
        },
        "required": ["member"],
    },
}
