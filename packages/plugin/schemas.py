"""Tool schemas — what the LLM reads to decide when to call the bus tools."""


def _limited(desc: str) -> str:
    return desc


SWARM_POST = {
    "name": "hive_post",
    "description": _limited(
        "Send a message on the in-session swarm bus so the wave's members can cooperate. Use for "
        "findings a teammate needs, questions, progress worth sharing, decisions needing the "
        "coordinator, completion notices, or a verdict on a teammate's report. Kinds: directive, "
        "question, finding, progress, need_decision, task_done, verdict, steer, ack. Addressing: a "
        "worker (spawned by the coordinator) reaches the coordinator and its sibling workers, never "
        "the primary — escalation goes through the coordinator, which is the only member that "
        "reports up to the chat. A steer goes to exactly one lane and is injected into its next "
        "step. A verdict says what it decided: subject PASS or FAIL, body 'of=<task_done seq>'; a "
        "FAIL blocks hive_close with its text, and a PASS about an older report does not unlock a "
        "newer one. Only visible inside the current swarm room; members receive it via hive_inbox. "
        "Keep the body short (2000 chars max)."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "kind": {
                "type": "string",
                "description": (
                    "Message kind: directive, question, finding, progress, need_decision, "
                    "task_done, verdict (subject PASS|FAIL + body 'of=<seq>'), steer (one addressee), "
                    "ack."
                ),
            },
            "subject": {"type": "string", "description": "Short subject line (140 chars max)."},
            "body": {"type": "string", "description": "Message body, markdown-safe (2000 chars max)."},
            "channel": {
                "type": "string",
                "description": (
                    "Optional topic channel (lowercase, 1-24 chars: letters, digits, - or _). A "
                    "post lands in 'main' unless you name one; hive_inbox(channel=...) reads only "
                    "that channel without marking the others read."
                ),
            },
            "to": {
                "type": "string",
                "description": (
                    "Optional addressee. A member's lane name ('backend'), 'coordinator' (the "
                    "elected one), a session id or its last 8 chars. 'primary' is the chat session: "
                    "the coordinator may address it, a worker may not (refused, naming the "
                    "coordinator to escalate through). 'all' broadcasts: from the coordinator to the "
                    "whole room, from a worker to its coordinator and sibling workers only."
                ),
            },
        },
        "required": ["kind", "body"],
    },
}

SWARM_INBOX = {
    "name": "hive_inbox",
    "description": _limited(
        "Read new swarm-bus messages addressed to you (broadcasts plus messages directed at "
        "your child session). Call after a mail notice, or poll occasionally during long work. "
        "Reading marks them read; already-read messages are not returned again. A channel read "
        "moves that channel's cursor only, so unread mail in the other channels stays unread."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "limit": {
                "type": "integer",
                "description": "Max messages to return (1-50, default 20).",
            },
            "channel": {
                "type": "string",
                "description": (
                    "Read one channel (e.g. 'db'). Omit for everything, including every channel. "
                    "A steered message that was already injected is never re-delivered."
                ),
            },
        },
    },
}

SWARM_READ = {
    "name": "hive_read",
    "description": _limited(
        "Read the board without consuming mail: a cursor-free view, oldest first, with paging "
        "and search. hive_inbox is the mailbox (it marks messages read); this reads history "
        "without moving a cursor. It shows what YOU may see — broadcasts, mail addressed to you "
        "and your own posts — and the room-wide view is reserved for the primary and the "
        "coordinator (all=true). Pass 'since' or 'before' with a seq to page, 'query' for a "
        "substring, or 'channel' for one topic. Nothing here is marked read."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "since": {
                "type": "integer",
                "description": "Return messages with seq greater than this (default 0 = from the start).",
            },
            "before": {
                "type": "integer",
                "description": "Return messages with seq lower than this — page backwards.",
            },
            "limit": {"type": "integer", "description": "Max rows (1-200, default 50)."},
            "query": {
                "type": "string",
                "description": "Substring to match against subject, body and sender.",
            },
            "channel": {
                "type": "string",
                "description": "Only messages posted in this channel (e.g. 'db').",
            },
            "all": {
                "type": "boolean",
                "description": (
                    "Room-wide view, including mail between other members. Primary and "
                    "coordinator only; a worker is refused and told to read its own scope."
                ),
            },
        },
        "required": [],
    },
}

SWARM_BOARD = {
    "name": "hive_board",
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
    "name": "hive_claim",
    "description": _limited(
        "Claim exclusive work on an item (a file, a task id, a zone) so two siblings do not "
        "duplicate or clobber each other; release it when done. Claims expire automatically "
        "(default 600 s, max 3600 s). The claim is keyed by your session, so renaming your lane "
        "does not lose it. A claim held by someone else returns ok:false with the holder's "
        "session and lane label (holder_label) — wait or pick another item."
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

SWARM_RELEASE = {
    "name": "hive_release",
    "description": _limited(
        "Release a claim you hold so a sibling can take it. Same effect as hive_claim with "
        "action='release'. Retiring a member releases its claims automatically."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "item": {"type": "string", "description": "Item to release."},
            "resource": {"type": "string", "description": "Alias for item."},
        },
        "required": [],
    },
}

SWARM_STATUS = {
    "name": "hive_status",
    "description": _limited(
        "Digest of the current swarm: the primary's coordinator and the workers it spawned, each "
        "with role, lifecycle state and unread count; the budget({children_max, workers_max, "
        "spawn_depth, active, pending, leaves, free, running, idle, sleeping, retired, "
        "limits_source}) so you can see the 6-child ceiling (1 coordinator + 5 workers, the host's "
        "default) before spawning — children_max comes from the "
        "host's delegation config, not from this plugin; the plan still waiting for a child, recent "
        "message subjects, open claims and blackboard keys. Call when joining mid-run or before "
        "spawning anything. Pass 'ref' (room id or its last 8 chars) to read a room you are a "
        "primary or a member of."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "ref": {
                "type": "string",
                "description": (
                    "A room reference: the swarm id, its parent session, or the last 8 chars. "
                    "Only that room's primary and its members may read it."
                ),
            },
        },
        "required": [],
    },
}

SWARM_REGISTER = {
    "name": "hive_register",
    "description": _limited(
        "Hold a slot on the swarm board for the child you are about to spawn, and get back the "
        "delegate_context block to pass unchanged to delegate_task. Placement follows the rank "
        "matrix: the primary registers the wave's coordinator (its first registration is the "
        "coordinator by default, or 'specialist' when it deliberately runs a wave with no "
        "coordinator); the coordinator registers workers. A worker is refused — the coordinator "
        "owns every spawn below it, and delegation depth is exactly 2. The caller must already "
        "be in a room (its own, or a member of one); a session with no room is refused instead "
        "of opening one. Nothing is spawned here."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "role": {
                "type": "string",
                "enum": ["coordinator", "specialist", "engineer", "worker", "leaf"],
                "description": (
                    "Topology role. From the primary: 'coordinator' (plans, spawns and closes the "
                    "wave) or 'specialist' (a peer, only when skipping the coordinator). From the "
                    "coordinator: 'worker' (one lane; 'leaf' is the same rank). A lane label is "
                    "accepted as the member's name."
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
            "channels": {
                "type": "string",
                "description": (
                    "Optional channel subscription for the lane, e.g. 'db,schema' (or '*' for "
                    "everything, the default). It is what the lane is expected to follow; "
                    "hive_inbox(channel=...) reads one of them without touching the others."
                ),
            },
            "n": {
                "type": "integer",
                "description": (
                    "Fan-out: hold N sibling slots in one call and get N delegate_context "
                    "blocks (names lane, lane-2, …). Refused when the room has fewer free slots."
                ),
            },
            "fork_from": {
                "type": "string",
                "description": (
                    "Copy another lane's goal, brief and channels (a lane name or session). "
                    "'Clone what that one was told' — goal may then be omitted."
                ),
            },
        },
        "required": ["role"],
    },
}

SWARM_MEMBERS = {
    "name": "hive_members",
    "description": _limited(
        "Roster of the current swarm: each member's role, lifecycle state "
        "(active/idle/sleeping/retired), subagent id, parent session, unread count and last-seen "
        "age, plus the budget ({children_max, active, pending, free, running, idle, sleeping, "
        "retired}). ``roster`` also lists slots still waiting for a child; ``members`` holds only "
        "sessions that exist. An idle or failed member is still there: wake it rather than "
        "spawning a replacement."
    ),
    "parameters": {"type": "object", "properties": {}},
}


SWARM_RETIRE = {
    "name": "hive_retire",
    "description": _limited(
        "Release a member's slot for good: it becomes 'retired', its spawn slot closes, its open "
        "claims are released at once and it can no longer be woken or addressed. Use it when a "
        "lane is abandoned — not for a member that merely finished or failed (that one is 'idle' "
        "and can be woken with hive_wake). Authority follows the rank: the primary retires "
        "anyone, the coordinator its workers, a worker nobody. 'member' also accepts slot:<id> to "
        "cancel a plan that never spawned. The primary itself cannot be retired."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "member": {
                "type": "string",
                "description": (
                    "Member lane name or session id (last 8 chars accepted), or slot:<id> to "
                    "cancel a pending slot."
                ),
            },
            "reason": {"type": "string", "description": "Optional one-line reason for the record."},
        },
        "required": ["member"],
    },
}

SWARM_RENAME = {
    "name": "hive_rename",
    "description": _limited(
        "Name a lane. Hermes calls every child a 'leaf', which is a rank, not a name — this "
        "sets the display name the board, the wake lines and the trace use (made unique in "
        "the room). The rank is unchanged and still reported as 'kind'. Allowed to the "
        "primary (anyone) and the coordinator (its workers)."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "member": {"type": "string", "description": "Member name, session id or its last 8."},
            "new_name": {"type": "string", "description": "What to call it, e.g. 'api-cast'."},
        },
        "required": ["member", "new_name"],
    },
}

SWARM_TRACE = {
    "name": "hive_trace",
    "description": _limited(
        "What each lane is doing right now: the newest tool calls a member actually made, "
        "recorded in-process as they happened (tool, target, age). Use it when a lane looks "
        "quiet — 'stalled' means an active member has neither run a tool nor posted for a "
        "while. Optionally one member; default is the whole room. This is activity, not "
        "tokens."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "member": {"type": "string", "description": "Member name, session id or its last 8."},
            "limit": {"type": "integer", "description": "Events per read (1-50, default 20)."},
        },
        "required": [],
    },
}

SWARM_ESCALATE = {
    "name": "hive_escalate",
    "description": _limited(
        "Climb one rank with a question you cannot answer yourself. action='open' asks the next "
        "rank up — a lane's parent, the coordinator's primary, the primary's owner — and marks your "
        "step waiting; action='up' passes an escalation you hold one rank further, carrying what you "
        "already tried; action='resolve' answers one you hold, and the answer is delivered to the "
        "asker; action='list' shows what is open and who holds it. Nobody skips a rank, and only the "
        "holder, the primary or the owner may resolve."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "description": "open | resolve | up | list (default list)."},
            "question": {"type": "string", "description": "For open: the decision you need, one or two sentences."},
            "tried": {"type": "string", "description": "What you already attempted, so the next rank does not repeat it."},
            "answer": {"type": "string", "description": "For resolve: the decision."},
            "id": {"type": "integer", "description": "For resolve/up: the escalation id."},
            "to": {"type": "string", "description": "Optional: address a specific member instead of the next rank up."},
        },
        "required": ["action"],
    },
}

SWARM_BRIEF = {
    "name": "hive_brief",
    "description": _limited(
        "What this lane must produce, and what proves it. Call it once when you start a step: it "
        "returns the step's goal and role, its output contract, the gate that must pass before it "
        "counts as done, the artifacts you are meant to consume, who to report to, and the moves "
        "that are legal from here. Cheaper and more accurate than reading the room."
    ),
    "parameters": {"type": "object", "properties": {}, "required": []},
}

SWARM_RESULT = {
    "name": "hive_result",
    "description": _limited(
        "Post the typed output of your step. name is the artifact the gate expects ('result' unless "
        "the step says otherwise); type is one of result, report, patch, plan, verdict, evidence, "
        "review, handoff, note. A repeat for the same attempt REPLACES the earlier artifact, so a "
        "retried step cannot leave two versions behind. The reply says whether the step's gate now "
        "passes — 'complete' is refused until it does. Long output belongs in a file: name the path "
        "in meta and keep the body under 8000 chars."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "Artifact name the gate expects (default 'result')."},
            "type": {
                "type": "string",
                "description": "result | report | patch | plan | verdict | evidence | review | handoff | note",
            },
            "body": {"type": "string", "description": "The artifact itself (8000 chars max)."},
            "meta": {
                "type": "object",
                "description": "Structured facts a reader should not have to parse out of prose: paths, commit shas, the command you ran and its exit code.",
            },
        },
        "required": [],
    },
}

SWARM_STEP = {
    "name": "hive_step",
    "description": _limited(
        "Move a step: start, complete, fail, skip, retry or waiting. complete is refused while the "
        "step's gate is open, and the refusal names what is missing — so 'done' means done. A lane "
        "moves its own step; the coordinator or the primary may move any step."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "description": "start | complete | fail | skip | retry | waiting",
            },
            "id": {"type": "integer", "description": "Step id; defaults to the step you hold."},
            "reason": {"type": "string", "description": "One line: why this move."},
        },
        "required": ["action"],
    },
}

SWARM_PLAN = {
    "name": "hive_plan",
    "description": _limited(
        "The wave's threads — a plan that maintains itself. action='set' takes a list of "
        "{id, title, owner}; action='show' returns them with a derived state (done when the "
        "owner's newest post is task_done, blocked when it is need_decision, active while it "
        "works); action='clear' empties it. Owner may be a lane name or 'primary'. Nobody "
        "has to remember to update it, which is the point."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "description": "set | show | clear (default show)."},
            "threads": {
                "type": "array",
                "items": {"type": "object"},
                "description": "For set: [{id, title, owner}].",
            },
            "template": {
                "type": "string",
                "description": (
                    "Lay out a wave as steps instead of threads: chain (a pipeline, each step "
                    "gated on its own 'result'), fanout (independent slices plus a join gate), or "
                    "review-loop (produce, judge, revise). Each created step carries its output and "
                    "the gate a lane must satisfy before it counts as done."
                ),
            },
            "lanes": {
                "type": "array",
                "items": {"type": "string"},
                "description": "For template: lane names, in order. Defaults are supplied per shape.",
            },
            "goal": {"type": "string", "description": "What this wave is for, one sentence."},
            "acceptance": {"type": "string", "description": "What 'done' means, in words."},
        },
        "required": [],
    },
}

SWARM_DIFF = {
    "name": "hive_diff",
    "description": _limited(
        "The working tree, now: `git status --short` and `git diff --stat` in the repo that "
        "contains workdir (default: the current directory), plus the claims and the files a "
        "named lane has mentioned. workdir must resolve inside the session's cwd or "
        "HERMES_SWARM_DIFF_ROOTS; git runs with --no-textconv and no external diff or hooks, so "
        "a repository cannot name a program to run. A chat child shares the workspace, so this "
        "is evidence rather than per-worker attribution — say so when you report it."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "workdir": {
                "type": "string",
                "description": "A path inside an allowed root (default: cwd). Outside it is refused.",
            },
            "member": {"type": "string", "description": "Attribute claims/files to this lane."},
            "max_bytes": {"type": "integer", "description": "Cap per section (default 8000)."},
        },
        "required": [],
    },
}

SWARM_KILL = {
    "name": "hive_kill",
    "description": _limited(
        "Stop a member that is running away with its lane — a hung command, a loop, a "
        "worker that will never finish. Returns the exact delegate_task(action='stop', "
        "subagent_id=...) call for you to make; it cannot interrupt anything itself. The "
        "lane becomes idle when it stops and stays wakeable, so this is reversible: "
        "hive_wake resumes it, hive_retire is the one that gives the slot up. Allowed to "
        "the primary (anyone) and the coordinator (its workers)."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "member": {"type": "string", "description": "Member name, session id or its last 8."},
            "name": {"type": "string", "description": "Alias for member."},
            "reason": {"type": "string", "description": "Recorded on the board."},
        },
        "required": ["member"],
    },
}

SWARM_CLOSE = {
    "name": "hive_close",
    "description": _limited(
        "Close the wave: stamp the room done, so 'finished' is a fact someone wrote instead "
        "of an inference from inactivity. Only the primary or the coordinator may close. "
        "Closing wakes nobody again and refuses new registrations, but keeps the whole "
        "history readable and still accepts a post-mortem message. Idempotent — a second "
        "close returns the first stamp. Refused while a reported task_done has no PASS verdict "
        "from a member that did not do the work, or while a FAIL stands; force=true closes "
        "unverified and the board records that. Do it once the coordinator's task_done has landed."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "reason": {"type": "string", "description": "Optional one-line reason for the record."},
            "force": {
                "type": "boolean",
                "description": "Close even though nobody verified the reported work; the board records it as unverified.",
            },
        },
        "required": [],
    },
}

SWARM_WAKE = {
    "name": "hive_wake",
    "description": _limited(
        "Wake a finished or failed member instead of spawning a replacement. It does NOT spawn: "
        "it returns the exact call to make — delegate_task(action='continue', subagent_id=..., "
        "message=...) — puts the member back to 'active' and refuses with the reason when it is "
        "retired, is the primary, or has no subagent id on record. Authority follows the rank: "
        "the primary wakes anyone, the coordinator its workers, a worker nobody. Waking keeps the "
        "6-child budget intact."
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
                    "What to tell it (1000 chars max). If the member is still RUNNING this "
                    "is delivered as a steer, injected at its next step between tool calls; "
                    "if it is idle it is the message the continue call carries."
                ),
            },
        },
        "required": ["member"],
    },
}
