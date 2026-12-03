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
                    "Optional direct addressee: a sibling's child session id (last 8 chars accepted), "
                    "or the coordinator as 'coordinator' / 'parent' / 'lead'. Omit for broadcast."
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
        "Digest of the current swarm: member roster with roles and status, the spawn plan and "
        "its pending slots, recent message subjects, open claims, blackboard keys, and per-member "
        "unread counts. Call when joining mid-run or before posting, so you know who is doing what."
    ),
    "parameters": {"type": "object", "properties": {}},
}

SWARM_REGISTER = {
    "name": "swarm_register",
    "description": _limited(
        "Hold a slot on the swarm board for a worker you are about to spawn. Registers a pending "
        "member (role, goal, optional brief) and returns a ready-to-paste delegate_context block: "
        "pass it unchanged to delegate_task. Opens the session's room if this is the first call. "
        "The child that starts with the matching role claims "
        "the slot automatically. This never spawns anything — the coordinator still calls "
        "delegate_task, one call per slot."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "role": {
                "type": "string",
                "description": "Short lane name, e.g. java-1, tester, docs. Matched case-insensitively when the child starts.",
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
        "Roster of the current swarm with each member's status (pending/active/done/departed), "
        "role, unread count and last-seen age. ``roster`` also lists slots still waiting for a "
        "child (status pending); ``members`` holds only sessions that exist. Use it "
        "to see who is live before posting, or which planned lane is missing."
    ),
    "parameters": {"type": "object", "properties": {}},
}
