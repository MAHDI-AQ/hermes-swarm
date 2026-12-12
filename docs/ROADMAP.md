# Roadmap — `hermes-swarm`

Durable horizon index. This page says **what ships next, in what order, and behind which gate**. It is
the only roadmap; sprint detail lives in the per-release plans it links to.

| Horizon | Scope | Status | Gate to cross | Plan |
|---|---|---|---|---|
| **v25.0.0** | Production-readiness: 100% plugin-only core, separation-of-concerns splits, real 3-OS install matrix, security red team, scenario E2E, marketplace packaging | **current — gate-red, untagged** | `python scripts/audit_score.py` exits `0` over the 13 final domain packages | [`docs/v25/plan.md`](v25/plan.md), [`docs/v25/release-gate.md`](v25/release-gate.md) |
| **v25.1** | Invisible plumbing: path virtualization, implicit human claims, event-driven claim waits, auto-oracles and in-submit verification | planned, **blocked on the v25.0.0 tag** | Wave 1 exit targets in SwarmBench | [`docs/v26/AUTONOMIC-SWARM-PLAN.md`](v26/AUTONOMIC-SWARM-PLAN.md#wave-1-v251-invisible-plumbing-and-workspace-virtualization) |
| **v25.2** | Cross-session memory, dual-database lifecycle sync, host/environment resilience (updates, MCP tools, provider outages, sleep, non-git folders) | planned, **blocked on v25.1** | Wave 2 exit targets in SwarmBench | [`docs/v26/AUTONOMIC-SWARM-PLAN.md`](v26/AUTONOMIC-SWARM-PLAN.md#wave-2-v252-cross-session-memory-dual-database-sync-and-host-resilience) |
| **v26.0** | Elastic auto-sizing, autonomic failure reshaping, reversible landing, proof capsules, repo flywheel | planned, **blocked on v25.2** | Wave 3 exit targets + a green `v25.0.0` tag in history | [`docs/v26/AUTONOMIC-SWARM-PLAN.md`](v26/AUTONOMIC-SWARM-PLAN.md#wave-3-v260-elastic-auto-sizing-autonomic-self-healing-and-reversibility) |
| **v27 discovery** | Read-only 120-question universal-harness discovery: 12 domains across tools, topologies, projects, context, models, silent bugs, friction, lifecycle, verification, UX, observability and simplification | planned, **blocked on v25.0.0 and v26.0** | 120/120 answered with `file:line` evidence; 3 reports + scorecard returned to the external consultant | [`docs/v27-discovery/README.md`](v27-discovery/README.md), [`QUESTION-BANK.md`](v27-discovery/QUESTION-BANK.md) |
| **SwarmBench** | Continuous end-to-end verification suite: 10 scripted scenarios, deterministic mock model in CI, real models in release labs | planned, **grows with every wave** | 10/10 scenarios green on the release candidate | [`docs/v26/AUTONOMIC-SWARM-PLAN.md`](v26/AUTONOMIC-SWARM-PLAN.md#wave-4-swarmbench-continuous-verification-suite) |

## The one rule

**No v26 code before the `v25.0.0` tag.**

- The release gate at [`docs/v25/release-gate.md`](v25/release-gate.md) scores 99 of 101 questions PASS
  and still exits `1` on one blocking row: `OS-02` P1 unverified (macOS APFS case-collision/TCC);
  `ARCH-08` (P2) is the one non-blocking FAIL. `INS-03` P0, `INS-06` P1 and `INS-08` P1 are now PASS
  in the final INS package. While the gate is red, `v25.0.0` does not exist and neither does any
  branch for the work below.
- Wave 1 lands on `v25.1-invisible-plumbing`, Wave 2 on `v25.2-dual-store`, Wave 3 on
  `v26-autonomic-lifecycle`. Each branch is cut from the tagged release, never from an untagged trunk.
- **v27 discovery starts only after `v26.0` is closed and tagged.** It is a read-only 120-question
  audit; it edits no runtime code and fixes nothing. Its three reports and scorecard are the evidence
  base for the external consultant's v27 master plan.
- Work that would only make sense after v26 (capacity shapes beyond the host profile, distributed
  execution, hosted sync) is **not** on this roadmap and must not be pre-built behind flags.

## Standing constraints (apply to every horizon)

- **100% plugin-only.** Zero edits to `hermes-agent` core, zero coupling to `antigravity-hermes-bridge`.
- **Exactly nine public tools.** `hive_scope`, `hive_spawn`, `hive_post`, `hive_inbox`, `hive_memory`,
  `hive_artifact`, `hive_task`, `hive_review`, `hive_submit`. New capability is an `action` enum, a
  gateway route under `/api/plugins/hermes-swarm/`, or a `/swarm <subcommand>` — never a tenth tool.
- **Additive persistence only.** `SCHEMA_VERSION` and `LINEAGE_SCHEMA_VERSION` move by in-place,
  idempotent migration; every older database upgrades with zero data loss. Board API stays `"v": 3` and
  its changes are strictly additive.
- **No module over 1,100 lines.** New logic goes into focused submodules.
- **Governance is not negotiable.** Independent read-only verdicts, no self-approval, human-only
  `needs_you`, append-only open-scope messages, read-only (`?mode=ro`) GET routes, close as a
  verification gate.

## Where the detail lives

| Doc | What it answers |
|---|---|
| [`docs/v25/plan.md`](v25/plan.md) | How `v25.0.0` gets to green: plugin-only core, module splits, install matrix, red team, E2E, packaging |
| [`docs/v25/release-gate.md`](v25/release-gate.md) | The exact command and the exact rows that still block the tag |
| [`docs/v26/AUTONOMIC-SWARM-PLAN.md`](v26/AUTONOMIC-SWARM-PLAN.md) | Waves 1–4: mechanics, module map, targets, stop conditions, acceptance evidence |
| [`docs/v26/README.md`](v26/README.md) | Short index into the v26 plan |
| [`docs/v27-discovery/README.md`](v27-discovery/README.md) | The v27 discovery plan: entry/exit gates, domains, deliverables, read-only rules |
| [`docs/v27-discovery/QUESTION-BANK.md`](v27-discovery/QUESTION-BANK.md) | The 120-question, 12-domain discovery bank and agent prompt |
| [`docs/ARCHITECTURE.md`](ARCHITECTURE.md) | How the current system is built |
| [`docs/BOARD-API.md`](BOARD-API.md) | Board API v3 contract the desktop cockpit consumes |
| [`docs/PROFILES.md`](PROFILES.md) | Role profiles and capability flags the elastic sizing builds on |
