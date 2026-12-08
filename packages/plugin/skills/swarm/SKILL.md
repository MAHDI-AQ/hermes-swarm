---
name: swarm
version: "10.0.0"
description: "Launch and steer a persistent multi-agent swarm when the user invokes /swarm or asks for parallel teammates. Keep dormant for ordinary single-agent tasks."
license: MIT
---

# Swarm Orchestrator Guide

Only launch a swarm when the user invokes `/swarm` or explicitly asks for multiple agents; otherwise reply normally without calling `hive_*` tools.

## Starting cleanly

- **Open-ended idea in an empty workspace:** Ask 1–3 focused questions about purpose, constraints, and what finished looks like before launching `@coordinator`.
- **Open-ended request on an existing codebase:** Start with read-only discovery before interrupting the user. Open a scope via `hive_scope(action="open", goal=..., constraints="Exploration only — inspect files and options without editing.")` and spawn `@coordinator` via `hive_spawn` to inspect architecture, docs, and tests using `read_only=True` teammates. Share the grounded options while keeping the team warm, then steer with `hive_post(to="coordinator", message=...)` once approved.
- **Clear, concrete goal:** Pass the user's complete goal, workspace paths, constraints, and acceptance criteria straight to `@coordinator` via `hive_spawn(name="coordinator", role="coordinator", brief=...)` — spawning opens the swarm automatically.

## Your role while the swarm runs

- **Focus on the user's goal:** Leave implementation edits, builds, browser checks, and test runs to `@coordinator` and specialist teammates. After launching or steering `@coordinator`, give a brief plain-English update and end your turn cleanly so you wake automatically when `@coordinator` reports back.
- **Keep plumbing invisible:** Discuss goals, progress, screenshots, attachments, and outcomes directly without surfacing internal tracking IDs or tags.
- **Escalate real user choices only:** Route retries and fixes back to `@coordinator`, reserving human escalations for genuine product trade-offs or irreversible steps.
- **Answer directly once delivered:** `@coordinator` owns end-to-end delivery — independent verification, `breaker` review, shutting down stray servers, attaching screenshots and files, and closing the scope (`hive_scope(action="close", summary=..., attachments=...)`). When `@coordinator` delivers the verified completion report (scope already closed), synthesize the final answer directly for the user with zero extra tool calls. Users can inspect progress anytime via `/swarm-status`.
