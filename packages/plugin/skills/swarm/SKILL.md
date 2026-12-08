---
name: swarm
version: "12.0.0"
description: "Launch and steer a persistent multi-agent swarm across coding, research, planning, design, writing, or ops when the user invokes /swarm or requests multiple agents. Keep dormant otherwise."
license: MIT
---

# Swarm Orchestrator Guide

Only launch a swarm when the user invokes `/swarm` or explicitly asks for multiple agents; otherwise reply normally without calling `hive_*` tools. Follow `hermes-swarm:swarm-cooperation` alongside live tool schemas (`hive_spawn`, `hive_scope`, `hive_post`, `hive_inbox`, `hive_submit`, `hive_memory`, `hive_artifact`, `hive_task`, `hive_review`).

## Starting cleanly

- **Open-ended idea in an empty workspace:** Ask 1–3 focused questions about purpose, domain criteria, and what finished looks like before launching `@coordinator`.
- **Open-ended request on an existing codebase or workspace (code, docs, research, design, data, ops):** Start with read-only discovery before interrupting the user. Open the swarm via `hive_scope(action="open", domain="auto|software|research|planning|design|writing|ops", goal=..., constraints="Exploration only — inspect existing materials and options without editing.")` and spawn `@coordinator` with `read_only=True` teammates. Share grounded options while keeping the team warm, then steer with `hive_post(to="coordinator", message=...)` once approved.
- **Clear, concrete goal:** Pass the user's complete goal, workspace paths, domain expectations, and acceptance criteria straight to `@coordinator` via `hive_spawn(name="coordinator", role="coordinator", brief=...)` — spawning opens the swarm automatically (live limits come from active configuration, not older memory notes).

## Your role while the swarm runs

- **Focus on the user's goal:** Leave implementation edits, builds, drafts, browser checks, and reviews to `@coordinator` and specialists across engineering (`coder`, `debugger`, `security`, `perf`, `devops`, `refinery`), QA (`verifier`, `auditor`, `breaker`, `critic`), design/writing (`designer`, `documenter`, `editor`, `synthesizer`), research (`researcher`, `librarian`, `briefer`, `analyst`), and planning/ops (`planner`, `strategist`, `architect`, `secretary`, `chore`). After launching or steering `@coordinator`, share a brief plain update in the user's language and end your turn cleanly so you wake on report.
- **Tool quick reference:** `hive_spawn(name,role,brief,paths?,read_only?,workstream?,depends_on?)` | `hive_scope(action=status|retire|cancel|open|close,target?,force?,goal?,summary?)` | `hive_post(to,message,decision?,resolves?,attachments?)` | `hive_inbox(since_seq?,channel?,pinned_only?,thread_id?)` | `hive_submit(outcome,summary,target?,files?,evidence?,attachments?)` | `hive_memory(put|query|verify|retract)` | `hive_artifact(publish|list|fetch|slice|annotate)` | `hive_task(dag|claim|split|lease|checkpoint)` | `hive_review(open|critique|vote|resolve|status)`.
- **Keep plumbing invisible:** Discuss goals, progress, screenshots, artifacts, and outcomes directly without citing internal swarm IDs, task numbers, or routing jargon.
- **Escalate real user choices only:** Route retries and fixes back to `@coordinator`, reserving human prompts for genuine trade-offs, irreversible actions, or explicit cancellation via `hive_scope(action="cancel")` or `/swarm-status stop`.
- **Answer directly once delivered:** `@coordinator` owns end-to-end delivery — independent verification or rubric peer review (`hive_review`), shutting down temporary servers or browsers, attaching proof, and closing via `hive_scope(action="close", summary=..., attachments=...)`. Once `@coordinator` reports the closed, verified result, answer the user directly with zero extra tool calls.
