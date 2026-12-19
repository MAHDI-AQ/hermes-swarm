# v0.30 implementation log

The only place where v0.30 work is recorded. A row is filled from a command that ran in this tree,
or it stays empty. **No row may claim a status this file cannot support with a command, a commit,
and a CI run id.**

Plan and invariants: [`V30-ZERO-GAP-SPEED-AND-ROOT-PHYSICS-PLAN.md`](V30-ZERO-GAP-SPEED-AND-ROOT-PHYSICS-PLAN.md).

## §0 Preserved `v0.29.0` trace autopsy (Stage 0)

Sources (both `arm-b-a1`, preserved and re-read in place, zero regeneration):

- Pair 1 `FUZZYAPP`: `scratch/v29-bench/runs/20261219T054500Z-ar3/ar3/arm-b-a1/` (`summary.json`,
  `orchestration-evidence.json`, `evidence/transcripts/`).
- Pair 2 `SPECPIPE-HO`: `scratch/v29-bench/runs/20261219T064500Z-ar1h/ar1/arm-b-a1/` (same files).

Observed Arm B protocol and domain tool evidence (all counts from the two `summary.json` files):

- **Pair 1 Arm B** — wall `1129.62 s`, `4` sessions, `144` tool calls = `47` `hive_*` + `97` domain.
  - `hive_*` by tool: `hive_post 17`, `hive_scope 11`, `hive_submit 11`, `hive_inbox 6`, `hive_memory 2`.
  - Domain by tool: `terminal 66`, `read_file 15`, `write_file 9`, `patch 4`, `search_files 1`,
    `skill_view 1`, `tool_describe 1`.
  - Per-seat wall/gap: orchestrator `232.47 s / 0.0 s`, `builder-1 386.18 s / 508.14 s`,
    `coordinator 0.0 s / 681.51 s`, `verifier-2 552.53 s / 0.07 s`; `resumption_idle_gap_s = 1189.72`
    (greater than wall — span bug in `_bus/finops_forensics.py`, fixed by Pod C).
  - Rejections (`protocol_rejections_count = 3`, all on `builder-1`): `invalid_param` x1 —
    `hive_task(action='lease', paths=[...])` received entries shaped `{cmd, exit_code, output_summary}`
    instead of strings / `{path}` objects; `stale_owner` x2 — `hive_submit` from a run generation
    superseded by step reclaim/reassign.
- **Pair 2 Arm B** — wall `2079.64 s`, `5` sessions, `169` tool calls = `26` `hive_*` + `143` domain.
  - `hive_*` by tool: `hive_scope 7`, `hive_inbox 5`, `hive_submit 5`, `hive_memory 4`, `hive_post 3`,
    `hive_spawn 2`.
  - Domain by tool: `terminal 54`, `read_file 37`, `patch 21`, `write_file 14`, `search_files 9`,
    `skill_view 6`, `tool_describe 2`.
  - Per-seat wall/gap: orchestrator `243.36 s / 0.0 s`, `coder-1 623.13 s / 0.0 s`,
    `coordinator 0.0 s / 483.62 s`, `verifier-2 723.61 s / 26.44 s`, `verifier-3 332.48 s / 0.0 s`;
    `resumption_idle_gap_s = 510.05 s`.
  - Rejections (`protocol_rejections_count = 5`): orchestrator seat x3 — `verification_gate` x2
    (`hive_scope(action='close')` before any independent verifier PASS) and `pocket_full` x1
    (`hive_spawn` into a P3 pocket already running its 2 specialist seats); `verifier-2` x2 —
    `not_found` x1 (`hive_submit` target `'@lane'` not present in scope) and `stale_owner` x1
    (submission after step reclaim/reassignment).

Elimination ownership for every trigger above:

- `verification_gate` (x2) + idle gap + scope/inbox polling → Pod A `wait=True` in-tool baton
  (Python closes only after verified PASS; Primary makes 1 launch call, never a close/status loop).
- `pocket_full` + `not_found` + `stale_owner` + worker chatter → Pod C `<=3`-call protocol diet:
  only judge-projected `hive_submit` for leaves/verifier, submit leniency for recoverable shape/alias
  cases, and no routine `hive_post(kind='info')` narration.
- `invalid_param` on `lease(paths=...)` → Pod C input normalization (paths entries given as dicts
  with unrelated keys are coerced/rejected cleanly instead of bouncing the whole lease).
- Sequential `Maker -> Verifier` + 97/143 domain calls → Pod B concurrent `@spec_test_author` at
  `t = 0`, Python pre-computed `PrecomputedVerifyBundle`, and a `<= 2`-turn `@verifier` sign-off.
- Frozen shared interface: [`packages/plugin/_runner/v30_contracts.py`](../../packages/plugin/_runner/v30_contracts.py).

## Wave status

`Status` is one of `not started`, `in progress`, `blocked`, `done`.

| Wave | Scope | Status | Commit | CI run | Tests |
|---|---|---|---|---|---|
| **30.0** | Trace autopsy + frozen `_runner/v30_contracts.py` | in progress | `—` | `—` | `—` |
| **30.1A** | Synchronous in-tool baton (`wait=True` kernel) | not started | `—` | `—` | `—` |
| **30.1B** | Concurrent `Maker \|\| Spec-Tester` + pre-computed 2-turn judge | not started | `—` | `—` | `—` |
| **30.1C** | RAM-first brain, `<=3`-call protocol diet, forensics math | not started | `—` | `—` | `—` |
| **30.1D** | Multi-slot parallel benchmark runner + speed canary | not started | `—` | `—` | `—` |
| **30.2** | Integration + 10-minute live speed canary + 8/8 CI gate | not started | `—` | `—` | `—` |
| **30.3** | 4-archetype generalization benchmark + `v0.30.0` release | not started | `—` | `—` | `—` |
