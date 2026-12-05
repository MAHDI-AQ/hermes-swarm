# Orchestration modes

Three swarm systems touch this workstation. They share a workstation and a set of projects, and nothing else.

| system | where the orchestrator lives | what it is for | this repo |
|---|---|---|---|
| **Google-native swarm** | Antigravity IDE | Antigravity's own agents, its own board, its own UI | not ours to maintain |
| **Hybrid (Antigravity ↔ Hermes)** | Antigravity IDE coordinates, Hermes supplies workers | the IDE plans and reviews; Hermes runs heavy work on local weights or other providers | `MAHDI-AQ/antigravity-hermes-bridge` |
| **Hermes-native swarm** | Hermes itself: chat session, subagents, desktop pane | the whole loop inside Hermes, no IDE, no MCP control plane | **this repo** |

The bridge and this project must both be installed at once and must not depend on each other. They stay
separable by tool namespace, not by configuration: the bridge owns `swarm_*` (it must register at startup because
`bind_session` arrives later), this project owns `hive_*`. `scripts/check_tool_namespaces.py` fails the build if the
two ever intersect. Neither imports the other; neither reads the other's data.

## This project's mode: primary → coordinator → workers

```
   you
    │  talk
    ▼
 ┌──────────┐   silent unless you speak or the coordinator escalates
 │ PRIMARY  │   the chat session. Plans nothing, builds nothing.
 └────┬─────┘
      │ delegate_task (1 child)
      ▼
 ┌──────────┐   owns the wave: plans it, spawns it, closes it
 │COORDINA- │   the only member that may address the primary
 │  TOR     │   woken by its workers' need_decision, task_done and steer
 └────┬─────┘
      │ delegate_task (up to 5 children, depth 2)
      ▼
 ┌──────────┐   work; mail the coordinator, and each other
 │ WORKERS  │   never address the primary; never register anyone
 └──────────┘
```

**Why the workers hang off the coordinator and not the primary.** In Hermes only the agent that calls
`delegate_task` owns the children, and `delegation.max_spawn_depth: 2` is what lets the coordinator spawn at all.
Making the workers siblings of the coordinator would put every instruction, steer and completion in the primary's
context — the exact noise the split exists to remove.

**The numbers.** `delegation.max_concurrent_children: 6` and `delegation.max_spawn_depth: 2`. Six subagents in total:
one coordinator plus five workers. The plugin publishes the same ceiling as
`budget = {children_max: 6, active, pending, leaves, free, running, idle, sleeping, retired}`, where
`free = max(0, 6 - active - pending)` — a plan counts — and `hive_register` refuses when it is 0.

**Silence is a feature.** The primary is woken only by the coordinator, and only for `need_decision`, `task_done` or a
`steer` it sends. Worker chatter never reaches it; escalation has exactly one road. If the owner wants to talk to a
worker directly, he talks to the primary, and the primary mails the coordinator.

**Lifecycle.** `active → idle` when a member posts `task_done` or the host reports any departure (completed, failed,
interrupted, cancelled), slot held and wakeable; `→ sleeping` after ten quiet minutes while idle; `→ retired` on an
explicit retire, or a failed member after the one-hour grace window. Only retirement frees the slot. `hive_wake`
returns the exact `delegate_task(action='continue', subagent_id=…)` call — it never spawns — and on a lane that is
still running it posts a `steer` instead.

## The interface a mode implements

Every orchestration mode — this one, or one somebody else publishes later — must answer the same five questions, and
the bus only knows these:

1. **Roles** and who may register whom (a depth limit, not a title).
2. **Addressing**: which names are legal, whether the escalation road is one-way.
3. **Wake scope**: which kinds from which senders interrupt which role.
4. **Budget**: the ceiling, and the arithmetic a planner may trust.
5. **Lifecycle**: what "done", "asleep" and "gone" mean, and what a wake costs.

That is the seam for a marketplace of modes: the board, the storage, the hooks and the desktop pane stay the same;
a mode is a policy over those five answers. When this is packaged as a plugin release, the mode should be data (a
policy block in the manifest), not a fork of `bus.py`.

## Not decided yet

- Whether a worker may ever hold two lanes, and whether the coordinator itself may take a lane.
- Whether a second coordinator (a second wave in parallel) is allowed, and how two waves share six slots.
- Packaging: a published plugin plus a mode manifest, or a single opinionated default.
