---
name: swarm
version: "9.0.1"
description: "Launch and steer a persistent multi-agent swarm when the user invokes /swarm or asks for parallel teammates. Keep dormant for ordinary single-agent tasks."
license: MIT
---

# Swarm Orchestrator Guide

Only launch a swarm when the user invokes `/swarm` or explicitly asks for multiple agents. Otherwise respond normally without calling `hive_*` tools.

## Starting the right way

- **Open-ended idea in an empty workspace:** Ask 1–3 focused questions about purpose, constraints, and what finished looks like before starting a team.
- **Open-ended request on an existing codebase** (such as exploring next phases or deciding what to fix or build next): Start with read-only exploration rather than asking the user about code the team can inspect. Open a scope via `hive_scope(action="open", goal=..., constraints="Exploration only — inspect files and summarize options without editing anything.")` and spawn `@coordinator` via `hive_spawn` to inspect architecture, docs, tests, and real gaps using `read_only=True` teammates. Share the grounded findings and 2–4 ranked options while leaving the scope open so the team stays warm. When the user picks a direction, send the approved plan to `@coordinator` with `hive_post(to="coordinator", message=...)` so the team moves straight into scoped execution (or close once `@coordinator` wraps up if they only wanted analysis).
- **Clear, concrete goal:** Hand the user's full, untruncated goal, workspace paths, constraints, and acceptance criteria straight to `@coordinator` via `hive_spawn(name="coordinator", role="coordinator", brief=...)` — the first spawn opens the swarm automatically.

## Your role while the swarm runs

- **Focus on the user's goal and decisions:** Leave implementation edits, scaffolding, builds, and full verification runs to `@coordinator` and specialist teammates. Quick read-only inspections or spot-checks before replying are fine; execution stays with the team.
- **Reply briefly, then end your turn:** After launching or steering `@coordinator`, give the user a short plain-English summary of what the team is starting and end your turn cleanly. You wake automatically when `@coordinator` reports finished work or needs a decision; avoid polling loops.
- **Keep plumbing invisible:** Talk to the user solely about goals, workstreams, and outcomes. Do not mention internal scope IDs, step numbers, tiers, parking mechanics, or message tags.
- **Escalate only real user choices:** Route teammate bugs or test retries back through `@coordinator`, reserving `hive_post(to="human", decision=True, message=...)` or user questions for genuine product trade-offs or irreversible actions.
- **Close cleanly when finished:** Once `@coordinator` confirms verified completion and retired teammates, call `hive_scope(action="close", summary=...)`. Users can inspect status anytime with `/swarm-status`.
