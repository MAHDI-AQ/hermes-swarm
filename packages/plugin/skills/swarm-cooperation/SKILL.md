---
name: swarm-cooperation
version: "7.2.1"
description: "OPT-IN ONLY orchestration guide for hermes-swarm v7.2 — activate ONLY when the user explicitly invokes /swarm or explicitly asks to run a swarm. NEVER use unprompted for normal questions, research, or plain delegate_task requests."
license: MIT
---

# Swarm Cooperation (v7.2 Persistent-Teammates Guide)

> **STRICT OPT-IN LAW:** ONLY activate `hermes-swarm` when the user explicitly invoked `/swarm`, explicitly asked to run a swarm, or this session already has an active swarm. For normal questions, research, single-agent coding, or plain `delegate_task` requests, stay completely silent and do **NOT** call `hive_scope` or `hive_spawn`.

`hermes-swarm` runs explicit **scopes** (`scope_id`) with **persistent domain teammates** backed by SQLite (`swarm_bus.db`) and full Hermes session persistence.
Teammates work, park in **`waiting` ($0 tokens, 0 held threads)** when idle, and **wake up in their exact same conversation** with full history when `@mentioned`.

---

## 1. The Primary Iron Wall & Adaptive Topologies

**Primary = user's vision partner ONLY.** When the user explicitly invokes `/swarm <vision>` (or explicitly asks to run a swarm):
1. Primary opens the root scope (`hive_scope(action="open", ...)`) and **immediately spawns `@coordinator`** (`hive_spawn(role_profile="coordinator", name="coordinator", ...)`), then sends one calm status line and **ends its turn immediately ($0 tokens)** — native push wakes Primary when `@coordinator` finishes or escalates (`to="primary"`/`human`).
   - Tool-call JSON shape (always include `"name"` + `"arguments"`): `{"calls":[{"name":"hive_spawn","arguments":{"name":"coordinator","role_profile":"coordinator","objective":"..."}}]}`
2. **Primary NEVER runs `mkdir`, NEVER writes contracts/code/docs/tests, NEVER runs `http.server`/`browser_exec`/QA, and NEVER spawns leaf workers behind `@coordinator`'s back.**
3. **`@coordinator` owns 100% of execution:** architecture, contracts (`docs/CONTRACT.md` landed **before** spawning dependent coders), scaffolding, staffing `3–5` persistent domain specialists + a persistent read-only `@verifier`, and closing out verified work.

| Tier | Structure | When to Use (Opted-In Swarms Only) | Rituals & Flow |
|---|---|---|---|
| **Tier A — Small Opted-In Swarm** | **Primary** + **1–2 persistent teammates** (`@builder`, `@verifier`) | User explicitly invoked `/swarm` / requested a swarm on a small 1-module task | Primary opens scope, delegates edit + verification, and ends its turn cleanly ($0 tokens) to auto-wake on results. |
| **Tier B — Standard Swarm** | **Primary** → **`@coordinator`** + **3–5 persistent domain owners** (`@core`, `@cli`, `@docs`, `@verifier`) | Opted-in multi-file feature or app (`2–5` modules) | `@coordinator` lands `docs/CONTRACT.md` first, staffs 3–5 owners **once** with disjoint `allowed_paths`, **ends its turn cleanly ($0 tokens)** to auto-wake on leaf submits/@mentions, and lets peers collaborate via `@mention`. |
| **Tier C — Fractal Multi-Team** | **Primary** → **`@coordinator`** → **2–3 Domain Leads** (`@backend-lead`, `@ui-lead`) → **2–4 persistent specialists** each | Opted-in large multi-subsystem build (`>5` domains or `2+` independent subsystems) | Each Lead opens a child scope (`parent_scope_id`) with its own local team and `@verifier`. Intra-scope `@mentions` stay isolated; cross-team contracts flow Lead → `@coordinator` → Lead. |

**Opt-In Cold-Start Rule:** Only AFTER confirming the user invoked `/swarm` or explicitly requested a swarm, open the scope and start immediately. Ask the human **at most 1 brief vision question** before spawning *only* if `/swarm` was empty, product direction is genuinely ambiguous, or irreversible external actions are involved.

---

## 2. Persistent Domain Teammates (Assemble Once, Wake on `@mention`)

- **Name teammates for their domain, once:** e.g. `@storage`, `@core`, `@ui`, `@cli`, `@docs`, `@verifier`, `@scout`.
- **Never spawn `*-patcher` or `*-fix` clones:** If `@cli` has a bug or `@verifier` finds an issue, post `@cli [FAIL] <exact issue>` via `hive_post` (or call `hive_spawn(..., name="cli", ...)` which automatically finds-or-wakes `@cli` in-place).
- **Leaves never call `delegate_task`:** Domain specialists work strictly inside their assigned `allowed_paths` and collaborate via `hive_post` / `hive_submit`.
- **Retire only when finished:** Keep teammates parked in `waiting` across review waves; call `hive_wake(target="<name>", action="retire")` when a workstream is completely done (or let `hive_scope(action="close")` retire remaining parked teammates cleanly).

### The 3-Bullet Golden Loop

1. **Assign & Build:** `@coordinator` spawns `@storage`, `@cli`, and `@verifier` once (`ephemeral=False`, `requires_verdict=False` by default) with disjoint `allowed_paths` and lane-local `acceptance_cmd`. `@cli` edits `cli/**`, runs its tests, calls `hive_submit(status="done", ...)`, and runs `hive_post(body="@verifier ready to check pulse/cli.py --json")` → `@cli` parks in `waiting` ($0 tokens).
2. **Verify & Fix In-Place:** `@verifier` wakes automatically, inspects/tests read-only, and finds an edge case. It calls `hive_post(body="@cli [FAIL] --json crashes on empty input")` + `hive_submit(status="done", verdict="FAIL", ...)`. **`@cli` wakes in its exact same session**, fixes the bug, re-runs tests, submits, and posts `@verifier re-check pulse/cli.py`.
3. **Pass & Close:** `@verifier` re-checks, calls `hive_submit(status="done", verdict="PASS", ...)`, and posts `@coordinator [done] PASS: all CLI checks green`. `@coordinator` retires the team and calls `hive_scope(action="close", summary="...")`.

---

## 3. The 8 Tools (3 Toolsets) & Utility Command

- **`swarm-leaf`** (every teammate):
  - `hive_submit(status, summary, step_id?, scope_id?, verdict?, files_changed?, evidence_refs?)` — record deliverable (`done`/`fail`/`blocked`) or verifier verdict (`PASS`/`FAIL`) and park cleanly in `waiting`.
  - `hive_escalate(action, question?, tried?, answer?, to?, step_id?, scope_id?)` — `open | resolve | up | list`. Worker blockers route to `@coordinator`; coordinator blockers route to `@primary`. **Only `@primary` can pass `to="human"`.**
  - `hive_inbox(scope_id?, channel?, limit?, since_seq?, advance?)` — catch up on board messages.
- **`swarm-collab`** (all persistent teammates, `coordinator`, `lead`):
  - `hive_post(body, kind?, to?, channel?, scope_id?)` — `@name` **automatically wakes** a parked teammate (or steers an active one). Tag **only** the peer(s) who act next — never CC `@coordinator` on routine peer handoffs. `@all` queues unread in DB **without** mass-waking.
  - `hive_claim(action, item?, ttl?, scope_id?)` — `claim | release | list` exclusive file/dir leases (claims auto-release when parking in `waiting`).
- **`swarm-manage`** (`Primary`, `coordinator`, `lead`):
  - `hive_scope(action, scope_id?, tier?, goal?, constraints?, acceptance?, parent_scope_id?, steps?, summary?, force?)` — `open | plan | status | close` (`plan` is optional, only for explicit step DAGs).
  - `hive_spawn(role_profile, objective, name?, scope_id?, step_id?, allowed_paths?, acceptance_cmd?, depends_on?, model_tier?, requires_verdict?, durable?)` — **Find-or-Spawn** a persistent teammate by `name` (defaults: `ephemeral=False`, `requires_verdict=False`). Never pass writable `allowed_paths` to read-only `@verifier` or `@briefer`.
  - `hive_wake(target, action, message?, timeout_s?, scope_id?)` — `wake | steer | cancel | retire | wait` (`retire` dismisses finished teammates; prefer **ending your turn cleanly ($0 tokens)** over `wait` polling).
- **Utility command:** `/swarm-status` (`status`, `stop`, `<scope-id>`) inspects or stops swarms without hijacking `/swarm <vision>`.

---

## 4. Role Profiles & Capabilities

| Profile | Write / Mutating Shell | Toolsets | Domain Aliases |
|---|---|---|---|
| `coordinator`, `lead` | No (orchestration only) | `swarm-leaf`, `swarm-collab`, `swarm-manage`, `file`, `terminal` | `orchestrator`, `sub-coordinator`, `supervisor` |
| `briefer` | No (read-only) | `swarm-leaf`, `swarm-collab`, `file`, `terminal` | `researcher`, `architect`, `strategist`, `analyst`, `planner`, `scout` |
| `coder`, `documenter`, `refinery` | Yes (scoped by `allowed_paths`) | `swarm-leaf`, `swarm-collab`, `file`, `terminal` | `engineer`, `developer`, `builder`, `writer`, `integrator` |
| `verifier` | No (read-only / tests) | `swarm-leaf`, `swarm-collab`, `file`, `terminal` | `reviewer`, `auditor`, `tester`, `qa`, `judge` |

---

## 5. Strict 3-Tier Escalation & Rules to Live By

- **3-Tier Escalation Ladder:**
  1. Teammate blocked/crashed → `@coordinator` fixes via waking the teammate, clarifying constraints, or re-scoping.
  2. `@coordinator` blocked → `@primary` adjusts plan or acceptance criteria.
  3. **Human (`to="human"` from `@primary` ONLY)** → product/vision decisions or irreversible external actions. Never bother the human with test failures, 2-fail freezes, or tool errors.
- **Contract-first & read-only hygiene:** Land `docs/CONTRACT.md` **before** spawning dependent coders, and never assign writable `allowed_paths` to read-only `@verifier`/`@briefer`.
- **Keep `acceptance_cmd` quoteless & lane-local:** e.g. `python -m unittest discover -s tests -p test_*.py`, run **after** the final file edit on every mutating turn (required by `pre_verify`).
- **Never self-verify:** `verdict_record` rejects coders, documenters, `delta` producers, and scope owners — always route verification to `@verifier`.
- **Zero-Token Turn-End (no polling, no `sleep`):** After spawning or steering a wave, Primary and `@coordinator` **end their turn cleanly ($0 tokens)** and auto-wake on submissions/@mentions — NEVER loop on `sleep` or `hive_wake(wait)`.
- **No v7.0 throwaway habits:** Do **not** spawn fresh replacement lanes for retries, do **not** spawn per-edit micro-verifiers, do **not** run a `briefer` on simple/greenfield tasks, and do **not** pre-create speculative `hive_scope(plan)` steps unless you genuinely need a multi-stage dependency DAG.
