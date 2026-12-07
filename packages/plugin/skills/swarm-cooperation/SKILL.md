---
name: swarm-cooperation
version: "8.2.2"
description: "OPT-IN ONLY orchestration playbook for hermes-swarm — activate ONLY when the user explicitly invokes /swarm or explicitly asks to run a swarm. NEVER use unprompted for normal questions, research, or plain delegate_task requests."
license: MIT
---

# Swarm Cooperation — Marketplace Playbook of Playbooks

> **STRICT OPT-IN LAW:** ONLY use `hermes-swarm` when the user explicitly invoked `/swarm`, explicitly asked to run a swarm, or this session already has an active swarm. For normal questions, research, single-agent edits, or plain `delegate_task` requests, stay silent and do **NOT** call `hive_scope` or `hive_spawn`.

`hermes-swarm` runs explicit **scopes** (`scope_id`) of **persistent teammates** backed by SQLite (`swarm_bus.db`) and full Hermes session history. Teammates park in **`waiting` ($0 tokens, 0 held threads)** between turns and **wake in their exact same conversation** on `@mention`.

---

## 1. Primary Iron Wall & Adaptive Topologies

- **Primary = vision partner ONLY:** On opted-in swarms, Primary handles **4-Path Vision Triage** (`skills/swarm/SKILL.md`), opens the root scope (`hive_scope(open)`), immediately spawns `@coordinator` (`hive_spawn(name="coordinator", role_profile="coordinator", ...)`), and **ends its turn immediately ($0 tokens)**. Primary never writes files, contracts, docs, or tests, never solo-explores whole brownfield repos, and never spawns leaves behind `@coordinator`'s back.
- **`@coordinator` owns 100% of execution:** discovery, architecture/contracts, staffing `3–6` persistent teammates once, picking the right Playbook below, coordinating `@mention` waves, pausing warm after discovery if requested, retiring finished teammates, and reporting verified completion to `@primary`.

| Tier | Structure | When to Use (Opted-In Swarms Only) | Flow |
|---|---|---|---|
| **Tier A — Direct Micro-Swarm** | Primary + `1–2` persistent teammates | Small opted-in single-focus task (no multi-module architecture) | Primary delegates, ends turn cleanly ($0 tokens), closes once verified. |
| **Tier B — Standard Team** | Primary → `@coordinator` + `3–6` persistent domain owners | Brownfield discovery/sprint, standard build, research/knowledge project, audit, RFC, or debug | `@coordinator` staffs domain owners **once** with `workstream` tags & scoped `allowed_paths`, ends turn ($0), wakes on events. |
| **Tier C — Fractal Multi-Team** | Primary → `@coordinator` → `2–3` Domain `@lead`s → `2–4` teammates each | Large multi-subsystem builds (`>5` domains / `2+` subsystems) | Each `@lead` opens a child scope (`parent_scope_id`); intra-scope chatter stays isolated; digests roll upward. |

---

## 2. Coordinator Playbook of Playbooks (Pick the Domain Recipe)

| Swarm Archetype | Core Persistent Team (`3–6`) | Tool & Write Posture | Verification & Done Standard |
|---|---|---|---|
| **0. Brownfield Discovery & Sprint Planning** | `2–3` `@researcher`/`@briefer`/`@auditor` scouts + `@architect` + `@strategist` | Strict `read_only=True` scan of architecture, roadmaps/specs, recent commits, build/test health & gaps (**0 code edits**; pass `allowed_paths` ONLY if user requested written plan files) | Grounded `file:line` inventory + `2–4` ranked sprint options sent via `@primary [discovery_ready]`; keep lanes **parked warm ($0)** until `@coordinator [approved]` |
| **1. Software / App Build** | `@architect` + `2–4` `@coder`/`@designer` + `@verifier` | Land shared contract (`docs/CONTRACT.md`) first; builders edit disjoint `allowed_paths`; `@verifier` tests read-only | Lane checks after final edits + independent `@verifier` end-to-end `PASS` |
| **2. Debugging & Forensics** | `@researcher`/`@inspector` + `@coder` fixer + `@verifier` | Investigators inspect read-only (`?mode=ro`, logs, repro); `@coder` writes surgical fix in root-cause paths | Proven root cause → minimal fix → repro dead + regression suite green |
| **3. Research, Synthesis & Knowledge Base** | `2–3` `@researcher`s + `@librarian` + `@auditor` | Inherit parent `web`, `browser`, `skills`, MCP & workspace tools; pass `allowed_paths` so researchers & `@librarian` write structured notes, indexes & drafts directly | Primary citations, valid cross-links/paths, zero fabricated claims (never force `pytest`) |
| **4. Architecture & Strategy RFC** | `@architect` + `@strategist` + domain leads + `@auditor` skeptic | Round 1 parallel analysis; Round 2 `@auditor`/`@verifier` red-teams gaps; `@architect` writes final RFC/ADR | All contradictions & edge cases closed; concrete spec saved |
| **5. UI/UX & Visual Polish** | `@strategist`/`@architect` + `@designer` + `@verifier` | Layout/token spec first → component/CSS edits → `@verifier` checks live browser/screenshots (`vision`, `browser`) across `320px..1440px` | Zero console errors; verified visual & responsive checks (`PASS`) |
| **6. Full Reality / Security Audit** | `2–4` subsystem `@auditor`s + `@documenter`/`@librarian` | `@auditor`s stay `read_only=True` on target source; report writer (or report-scoped `allowed_paths`) writes prioritized `AUDIT.md` | Every finding backed by `file:line` or repro evidence |
| **7. Large Refactor / Migration** | `@briefer` mapper + module `@coder`s (or Tier C `@lead`s) + `@verifier` | Map callers & invariants first → compat shim → disjoint module waves | Both old/new paths + migration/rollback tests pass |
| **8. Multi-Domain Ops & Infra** | `@researcher` scout + `@coder` builder + `@auditor` | Read-only inventory & blast-radius first → dry-run → human `to="human"` approval ONLY if destructive/irreversible | Dry-run clean + post-change health probe verified |

---

## 3. Generalized 13-Role Capability Matrix

Teammates inherit parent toolsets (`vision`, `web`, `browser`, `memory`, `skills`, active MCP servers, `file`, `terminal`) automatically (minus `swarm-manage` for leaves and `delegate_task` in active swarms). **Write freedom follows `@coordinator`'s `allowed_paths` and `read_only`, not job-title prisons:**

| Canonical Role | Aliases | Default Write Posture | When Scoped with `allowed_paths` | `can_judge` |
|---|---|---|---|---|
| `coordinator`, `lead` | `orchestrator`, `manager`, `supervisor` | Coordination docs (`docs/**`, `*CONTRACT*.md`, `*HANDOFF*.md`, `*SPEC*.md`, `*RFC*.md`) + `swarm-manage` | Explicit `allowed_paths` overrides default globs (e.g. index docs, external target paths); source code stays delegated | No |
| `architect` | — | Scoped writer (`allow_write=True`) | Writes specs, `CONTRACT.md`, ADRs, schemas | No |
| `strategist` | `analyst`, `planner` | Scoped writer (`allow_write=True`) | Writes strategy docs, roadmaps, synthesis notes | No |
| `librarian` | `curator` | Scoped writer (`allow_write=True`) | Writes knowledge bases, wikis, indexes, handoffs | No |
| `coder` | `engineer`, `developer`, `builder`, `implementer`, `leaf` | Full scoped writer + mutating shell | Writes source/tests; `requires_evidence_by_default=True` | No |
| `designer` | `ui`, `ux`, `visual` | Full scoped writer + mutating shell | Writes UI/CSS/assets; inherits `vision`/`browser`; code evidence gate | No |
| `documenter` | `writer`, `docs`, `scribe` | Scoped writer (`docs/**`, `*.md`, `**/*.md`) | Explicit `allowed_paths` overrides default globs (e.g. `.html`, `.json`, `.svg`, external doc paths) | No |
| `refinery` | `integrator`, `merger` | Full scoped writer + mutating shell | Integrates multi-writer conflicts & runs final suite | No |
| `briefer` | — | Read-only scout when `allowed_paths=[]` | Writes brief/context files inside explicit `allowed_paths` & emits `context_pack` | No |
| `researcher` | `scout`, `explorer`, `reader`, `inspector`, `forensics` | Read-only when `allowed_paths=[]` | Writes research notes/drafts inside explicit `allowed_paths` | No |
| `auditor` | — | Read-only on target source (`read_only` default) | Writes audit report inside explicit report `allowed_paths` (unless `read_only=True`); never judges code it edited | **Yes** |
| `verifier` | `reviewer`, `judge`, `tester`, `qa` | Read-only on target source (`read_only` default) | Writes verification report inside explicit report `allowed_paths` (unless `read_only=True`); never judges own code | **Yes** |

Pass `read_only=True` on `hive_spawn` whenever you specifically want strict zero-write isolation (e.g., brownfield discovery, pure independent code verification, or read-only live DB forensics).

---

## 4. Ironclad Operational Rules (Zero Churn, Zero Polling, Clean Close)

1. **Assemble once, wake on `@name` (NEVER clone bots):** Name teammates cleanly (`@core`, `@ui`, `@librarian`, `@verifier`) and tag `workstream="..."` on `hive_spawn` so the Overview groups workstreams cleanly. If follow-up or fixes are needed, post `hive_post(body="@ui fix ...")` or call `hive_spawn(name="ui", ...)` — **NEVER** spawn `shots`, `shots2`, `eyeball`, `verifyvis`, or `*-patcher` clones! Omit `step_id` on `hive_spawn` when creating new worker lanes (`step_id` is ONLY for retrying an existing pending/failed step — **never** pass `@coordinator`'s own `step_id` to child spawns). To dynamically expand a teammate's writable paths mid-run, pass `grant_paths=[...]` on `hive_post(kind="steer", ...)` or `hive_wake(action="steer", ...)` rather than prose-only grants.
2. **Brownfield-First & Warm Discovery Pause (NEVER cold-restart):** Inside existing projects (`"let's sprint"`, `"recommend next phases"`), run **Archetype 0** (`read_only=True`, zero edits) first: inspect roadmaps, specs, git history, tests, and connected tools before proposing or coding. Send `hive_post(body="@primary [discovery_ready] ...")` and park cleanly at `$0` **WITHOUT** closing scopes or retiring reusable teammates (`@architect`/`@strategist`); when `@primary` sends `[approved]`, wake/promote existing lanes with writable `allowed_paths` (`read_only=False`) alongside builders!
3. **Zero-Token Turn-End for BOTH Primary & `@coordinator`:** After spawning or steering a wave, **end your turn cleanly ($0 tokens)** — NEVER loop on `hive_wake(action="wait")` or shell `sleep`! You wake automatically when teammates submit, `@mention` you, or escalate.
4. **Teammates own their tools (don't bypass with `delegate_task`):** Leaves never call `delegate_task`; `@verifier`/`@designer` already inherit `vision`/`browser` tools directly when available on the parent.
5. **Verifier/Auditor `hive_submit` MUST specify `verdict`:** Standalone `@verifier`/`@auditor` steps do **NOT** need `requires_verdict=true` on `hive_spawn` (they ARE the judge — reserve `requires_verdict=true` for producer steps awaiting a separate judge). Always pass `verdict="PASS" | "FAIL" | "NEEDS_INFO"` explicitly on judge `hive_submit` — never omit `verdict`. For non-command docs/knowledge/planning tasks (`acceptance_cmd=""`), write-scoped non-code roles submit cleanly without needing dummy shell commands; for code tasks (`coder`/`designer`/`refinery`), run quoteless lane-local `acceptance_cmd` **after** your final edit before `hive_submit`.
6. **3-Tier Escalations:** Teammate blockers → `@coordinator` (solves & resolves via `hive_post`/`hive_escalate(resolve)`). `@coordinator` blockers → `@primary`. **Only `@primary`** uses `to="human"` for vision or irreversible approvals.
7. **Clean Closeout:** Before final `@primary [done]`, cancel obsolete pending steps (`hive_wake(action="cancel")`), retire finished teammates (`hive_wake(action="retire")`), and ensure zero active teammates/verifiers remain so `hive_scope(close)` records `verified: true`.
8. **Disjoint Artifact Folders:** Never assign the same shared directory (such as `artifacts/`) to multiple parallel workers' `allowed_paths` — give each lane its own subfolder (e.g. `artifacts/<lane>/`) or reserve `artifacts/` for `@verifier` / `@coordinator`.
9. **Browser & Server Cleanup:** Reuse a single `browser_exec` tab (`goto()`) instead of spawning multiple `new_tab()` calls, close opened test tabs before `hive_submit`, and stop temporary HTTP servers before retiring so no zombie audio or background processes linger.

---

## 5. The 8 Tools (3 Toolsets) & `/swarm-status`

- **`swarm-leaf`** (every teammate):
  - `hive_submit(status, summary, step_id?, scope_id?, verdict?, files_changed?, evidence_refs?)` — submit deliverable (`done`/`fail`/`blocked`) or verdict (`PASS`/`FAIL`/`NEEDS_INFO`) and park cleanly in `waiting`.
  - `hive_escalate(action, question?, tried?, answer?, to?, step_id?, scope_id?)` — `open | resolve | up | list` (`to="human"` root-owner only).
  - `hive_inbox(scope_id?, channel?, limit?, since_seq?, advance?)` — read bounded board messages.
- **`swarm-collab`** (all teammates, `coordinator`, `lead`):
  - `hive_post(body, kind?, to?, channel?, grant_paths?, scope_id?)` — `@name` auto-wakes parked teammates or steers active ones; `@all` queues unread without waking; pass `grant_paths=[...]` on `kind="steer"` (coordinator/lead/owner) to dynamically widen `allowed_paths`.
  - `hive_claim(action, item?, ttl?, scope_id?)` — `claim | release | list` exclusive file/resource leases (auto-released on park).
- **`swarm-manage`** (`Primary`, `coordinator`, `lead`):
  - `hive_scope(action, scope_id?, tier?, goal?, constraints?, acceptance?, parent_scope_id?, owner?, workstream?, steps?, summary?, force?)` — `open | plan | status | close`.
  - `hive_spawn(role_profile, objective, name?, scope_id?, step_id?, allowed_paths?, read_only?, workstream?, acceptance_cmd?, depends_on?, model_tier?, requires_verdict?, ephemeral?, durable?)` — Find-or-Spawn persistent teammate (`ephemeral=False`, `requires_verdict=False` by default — leave `requires_verdict` off on standalone `verifier`/`auditor` steps; omit `step_id` for new lanes, passing `step_id` ONLY to retry an existing pending/failed step and NEVER coordinator's own `step_id`). Always pass `"name"` and `"arguments"` in `tool_call`.
  - `hive_wake(target, action, message?, grant_paths?, timeout_s?, scope_id?)` — `wake | steer | cancel | retire | wait` (prefer ending turn at `$0` over `wait`; pass `grant_paths=[...]` on `action="steer"` to dynamically expand writable `allowed_paths`).
- **Utility command:** `/swarm-status` (`status`, `stop`, `<scope-id>`).
