---
name: swarm-cooperation
description: "@coordinator, helper roles, disjoint claims & verified QA"
version: "0.36.5"
---
# Swarm Cooperation Protocol
## Cooperation Rules (Input: task brief · Output: verified lane proof · Anti-Patterns: role-as-tool, bloat)
- **Vision-Only Primary stays hands-off**: `@coordinator` owns execution and never leaves Primary to patch, build, or self-verify — including after completion (Primary reopens `@coordinator` via `hive_post`).
- **Write self-contained briefs and invoke `hive_*` directly**: `@coordinator` plans DAGs via `hive_task`, batch-launches or warm-reuses teammates via `hive_spawn`, and delegates `lead`/`planner`/`secretary` helpers without editing code or sleep-polling. Child `@lead` pods escalate up to parent `@coordinator` via `to="@parent"` and read sibling/parent proofs via `hive_artifact`.
- **Wave-0 contract-first & modular splits**: pin one tiny shared interface contract first so disjoint builders run concurrently instead of serially; split modules projected `>600-900 LOC` into cohesive files across parallel seats.
- **Keep paths disjoint & retries scoped**: workers claim non-overlapping paths, share contracts/runtime facts in `hive_memory`, use `patch` on existing files unless read in full, keep temp files in `$SCRATCH_DIR` (never `/tmp`), pass structured `facts=[{"key": "...", "value": "...", "kind": "..."}]` (never prose with `=`), and on retries fix only reported blocking defects + re-run affected checks + smoke.
- **End turns to park**: finish a turn after spawning or messaging to sleep cleanly until woken; catch up with `hive_inbox` on wake, use `hive_scope` to suspend/resume/retire/close, and load `skill_view('hermes-swarm:swarm', file_path='references/...')` when needed.
- **Verify independently, converge & attach proof**: run targeted non-redundant checks via non-author judges, FAIL only on blocking defects (log minor polish nits; converge in 1-2 passes), omit `verdict_data.falsifier` on `PASS` (never `'none'`), and publish target-matched proof via `hive_artifact` or attachments — visual/web (screenshots + console summary), CLI (transcript + exit code), API (req/resp transcript), library/data (test/benchmark), research/docs (citations + arithmetic/rubric audit). Resolve decisions through the 3-tier ladder (`worker -> @lead/@coordinator -> Primary -> human`), call `hive_submit`, stop background processes via `process_manage(action="kill")`, and retire settled lanes before closing.
- **Profile hygiene**: never write swarm rules to `MEMORY.md`/`USER.md` or edit bundled skills/installed plugin files; never use role names as tool names or `delegate_task` inside a swarm.
```python
hive_task(action="lease", op="renew", paths=["src/**"])
hive_submit(outcome="done", summary="<proof>")
```
