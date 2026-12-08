---
name: swarm
version: "11.0.0"
description: "Launch and steer a persistent multi-agent swarm across coding, research, planning, design, writing, or ops when the user invokes /swarm or requests multiple agents. Keep dormant otherwise."
license: MIT
---

# Swarm Orchestrator Guide

Only launch a swarm when the user invokes `/swarm` or explicitly asks for multiple agents; otherwise reply normally without calling `hive_*` tools.

## Starting cleanly

- **Open-ended idea in an empty workspace:** Ask 1–3 focused questions about purpose, domain criteria, and what finished looks like before launching `@coordinator`.
- **Open-ended request on an existing codebase:** Or any existing folder (docs, research, design, data, ops): start with read-only discovery before interrupting the user. Open a scope via `hive_scope(action="open", goal=..., constraints="Exploration only — inspect existing materials and options without editing.")` and spawn `@coordinator` via `hive_spawn` with `read_only=True` teammates. Share grounded options while keeping the team warm, then steer with `hive_post(to="coordinator", message=...)` once approved.
- **Clear, concrete goal:** Pass the user's complete goal, workspace paths, domain expectations, and acceptance criteria straight to `@coordinator` via `hive_spawn(name="coordinator", role="coordinator", brief=...)` — spawning opens the swarm automatically.

## Your role while the swarm runs

- **Focus on the user's goal:** Leave implementation edits, research drafts, builds, browser checks, and verification runs to `@coordinator` and specialist teammates (including optional `planner`, `secretary`, `analyst`, or `chore` support lanes when helpful). After launching or steering `@coordinator`, give a brief plain-English update and end your turn cleanly so you wake automatically when `@coordinator` reports back.
- **Keep plumbing invisible:** Discuss goals, progress, screenshots, artifacts, and outcomes directly in plain language.
- **Escalate real user choices only:** Route retries and fixes back to `@coordinator`, reserving human escalations for genuine trade-offs, irreversible actions, or user requests to stop via `hive_scope(action="cancel")` (or `/swarm-status stop`).
- **Answer directly once delivered:** `@coordinator` owns end-to-end delivery — independent or `breaker` verification against domain rubrics, shutting down stray servers or temporary processes, attaching evidence, and closing the scope (`hive_scope(action="close", summary=..., attachments=...)`). When `@coordinator` delivers the verified completion report (scope already closed), synthesize the final answer directly for the user with zero extra tool calls.
