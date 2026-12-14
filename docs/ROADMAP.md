# Roadmap — `hermes-swarm`

Durable horizon index. This page says **what ships next, in what order, and behind which gate**. It is
the only roadmap; sprint detail lives in the per-release plans it links to.

| Horizon | Scope | Status | Gate to cross | Plan |
|---|---|---|---|---|
| **v0.25.0** | Production-readiness: 100% plugin-only core, separation-of-concerns splits, real 3-OS install matrix, security red team, scenario E2E, marketplace packaging | **tagged `v0.25.0` at `d13d2d5`**; gate PASS with one accepted P1 exception (OS-02); no GitHub Release | `python scripts/audit_score.py` exits `0` over the 13 final domain packages | [`docs/v25/plan.md`](v25/plan.md), [`docs/v25/release-gate.md`](v25/release-gate.md) |
| **v0.25.1** | Invisible plumbing: path virtualization, implicit human claims, event-driven claim waits, auto-oracles and in-submit verification | **Rolled into `v0.26.0`; no separate tag** — Wave 1 landed on `v25.1-invisible-plumbing` at `a7df413` and ships in the `v0.26.0` tag | Wave 1 exit targets in SwarmBench: rows 1–3 and 9 green (**15/15** bench) | [`docs/v26/AUTONOMIC-SWARM-PLAN.md`](v26/AUTONOMIC-SWARM-PLAN.md#wave-1-v251-invisible-plumbing-and-workspace-virtualization) |
| **v0.25.2** | Cross-session memory, dual-database lifecycle sync, host/environment resilience (updates, MCP tools, provider outages, sleep, non-git folders) | **Rolled into `v0.26.0`; no separate tag** — Wave 2 landed on `v25.1-invisible-plumbing` at `9e26719` and ships in the `v0.26.0` tag | Wave 2 exit targets in SwarmBench: rows 4–7 green (**15/15** bench) | [`docs/v26/AUTONOMIC-SWARM-PLAN.md`](v26/AUTONOMIC-SWARM-PLAN.md#wave-2-v252-cross-session-memory-dual-database-sync-and-host-resilience) |
| **v0.26.0** | Elastic auto-sizing, autonomic failure reshaping, reversible landing, proof capsules, repo flywheel | **tagged [`v0.26.0`](https://github.com/MAHDI-AQ/hermes-swarm/tree/v0.26.0)** — annotated tag on the release commit; CI-green on all five jobs; SwarmBench `15/15`; no open production gaps; **no GitHub Release and no marketplace listing** | Wave 3/4 exit targets; SwarmBench `15/15` green | [`docs/v26/AUTONOMIC-SWARM-PLAN.md`](v26/AUTONOMIC-SWARM-PLAN.md#wave-3-v260-elastic-auto-sizing-autonomic-self-healing-and-reversibility) |
| **v0.27.1** | Engine perfection across three layers: verification ground truth (judges test the real candidate/integrated tree), agent experience (tools, skills, MCP, context, topologies, models) and user experience (CLI/SSH parity, Cockpit hardening, fast tests), plus the memory-guard patch | **released as `v0.27.1`** (pre-1.0 semver; patch on `v0.27.0`, whose v27 code is at `5aad76d`) with a published GitHub Release; CI run `49189565557` green on six jobs at the v27 code, SwarmBench `15/15`, no open production gaps | Waves 1–5 each landed with its own recorded evidence in the implementation log; CI runs the unit suite on three OSes, the desktop build/SSR/browser checks and `check_tool_namespaces.py`; SwarmBench `15/15` | [`docs/v27/README.md`](v27/README.md), [`docs/v27/IMPLEMENTATION-LOG.md`](v27/IMPLEMENTATION-LOG.md) |
| **v0.28.0** | Official Hermes plugin SDK and marketplace foundation, `.swarm/` project architecture, 3-tier file brain, long-horizon focus, orchestration topologies, verification and AX upgrades | **in development on branch `v28-master`** — Wave 28.0 is `done`; Waves 28.1–28.3 are locally verified `in progress`; version carriers remain `0.27.1`; no `v0.28.0` tag, GitHub Release or marketplace listing | One pushed green CI run per wave before the next wave starts; wave scope and exit gates in the v28 plan | [`docs/v28/README.md`](v28/README.md), [`docs/v28/V28-MASTER-PLAN.md`](v28/V28-MASTER-PLAN.md), [`docs/v28/IMPLEMENTATION-LOG.md`](v28/IMPLEMENTATION-LOG.md) |
| **v0.27 discovery** | Read-only 120-question universal-harness discovery: 12 domains across tools, topologies, projects, context, models, silent bugs, friction, lifecycle, verification, UX, observability and simplification | **discovery complete** — three reports, the merged scorecard and the executive summary are in the directory and are the evidence base for the v0.27 plan; both entry gates were closed before it ran | 120/120 answered with `file:line` evidence; 3 reports + scorecard returned to the external consultant | [`docs/v27-discovery/README.md`](v27-discovery/README.md), [`QUESTION-BANK.md`](v27-discovery/QUESTION-BANK.md) |
| **SwarmBench** | Continuous end-to-end verification suite: 10 scripted scenarios, deterministic mock model in CI, real models in release labs | **implemented and green** — `15/15` (ten scenarios + five suite checks) in the `v0.26.0` tag, no production gaps open; CI runs it and uploads the records; **grows with every wave** | 10/10 scenarios green on the release candidate | [`docs/v26/AUTONOMIC-SWARM-PLAN.md`](v26/AUTONOMIC-SWARM-PLAN.md#wave-4-swarmbench-continuous-verification-suite) |

## The one rule

**No v0.26 code before the `v0.25.0` tag.** Both tags now exist: `v0.25.0` is an annotated tag at
`d13d2d5` on `v25-production-readiness`, cut from a green gate, and `v0.26.0` is an annotated tag on
the release commit of `v25.1-invisible-plumbing`.

- The release gate at [`docs/v25/release-gate.md`](v25/release-gate.md) scores 99 of 101 questions PASS
  and exits `0`: `records=101 passed=99 unresolved=2 blockers=0 accepted_exceptions=1`. `OS-02`
  (P1, macOS APFS case-collision/TCC) is the one accepted exception — signed, non-blocking until
  `2027-03-12`, blocking again the day after — and its manual non-FDA Mac checklist is still owed
  before the next release ([`docs/v25/os02-tcc-exception.md`](v25/os02-tcc-exception.md)).
  `ARCH-08` (P2) is the one non-blocking FAIL. `INS-03` P0, `INS-06` P1 and `INS-08` P1 are PASS
  in the final INS package.
- Tag evidence: CI run `48961535052` at `d13d2d5` is green on all five jobs (Windows, macOS, Linux,
  host-doctor, docs). GitHub Releases is still empty and no marketplace listing is published, so the
  tag is the artifact: install from `git checkout v0.25.0`.
- Waves 1–4 all landed on `v25.1-invisible-plumbing` (`a7df413`, `9e26719`, `717da95`, plus SwarmBench)
  and are cut together as the annotated tag `v0.26.0`; neither wave carries a separate tag. The planned
  `v25.2-dual-store` and `v26-autonomic-lifecycle` branches were never cut.
- Wave 1 evidence: `v25.1-invisible-plumbing` at `a7df413`, CI run `48985019000` green on all five
  jobs (Windows 1149/19, macOS 1144/24, Linux 1143/25; local 1151/17). **Rolled into `v0.26.0`; no
  separate `v0.25.1` tag.**
- Wave 2 evidence: `9e26719` on `v25.1-invisible-plumbing`, CI run `49000572842` green on all five
  jobs (Windows 1221/19, macOS 1216/24, Linux 1215/25; local 1223/17). **Rolled into `v0.26.0`; no
  separate `v0.25.2` tag.**
- v0.26.0 evidence: the annotated tag [`v0.26.0`](https://github.com/MAHDI-AQ/hermes-swarm/tree/v0.26.0)
  marks the release commit on `v25.1-invisible-plumbing`; that tagged tree is CI-green on all five jobs
  (Windows, macOS, Linux, host-doctor, docs), SwarmBench is `15/15` and no production gap is open.
  **No GitHub Release and no marketplace listing** — the tag is the artifact.
- **v27 discovery was gated on `v0.26.0` being closed and tagged, and that gate is now met.** It is a
  read-only 120-question
  audit; it edits no runtime code and fixes nothing. Its three reports and scorecard are the evidence
  base for the external consultant's v27 master plan.
- **v27 implementation is released as `v0.27.1`.** The v27 branch was cut from
  `4d85bad` on top of the `v0.26.0` tag (`5e80efb`). The governing plan is the consultant specification in
  [`docs/consultation/v27.md`](consultation/v27.md), indexed by [`docs/v27/README.md`](v27/README.md);
  every wave records its own evidence in [`docs/v27/IMPLEMENTATION-LOG.md`](v27/IMPLEMENTATION-LOG.md).
  Nothing outside that log may be described as done. The annotated `v0.27.1` tag and published GitHub
  Release are the release artifacts; the v27 code baseline is `v0.27.0` at `5aad76d`, and `v0.27.1`
  carries the global-memory guard patch.  Deferrals stay named there (the `FRIC-03/04/05/07` friction fixes, the live `MOD-05` classifier caller,
  a CI run covering the Wave 4 commit before the v27 prep commit).
- **v28 is in development on branch `v28-master`, cut from the tagged `v0.27.0` baseline.** The
  governing plan is [`docs/v28/V28-MASTER-PLAN.md`](v28/V28-MASTER-PLAN.md); wave results live only in
  [`docs/v28/IMPLEMENTATION-LOG.md`](v28/IMPLEMENTATION-LOG.md). Wave 28.0 is `done`; Waves 28.1–28.3
  are locally verified `in progress`; Waves 28.4–28.23 are `not started`. No v28 wave cuts a tag,
  GitHub Release or marketplace listing, and the version carriers remain `0.27.1` until the final wave.
- Legacy major-version labels are mapped to the canonical pre-1.0 tags in
  [`docs/VERSION-MAP.md`](VERSION-MAP.md); the pre-1.0 tag is the release name everywhere public.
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
- **Cohesive domain ownership, not line-count ceilings.** A module is organized by the domain it owns,
  and its length is an outcome, never a target. Do not split a working module to hit a line budget, and
  do not inline unrelated logic to shrink one. **Extract a shared helper only when two copies of the
  same rule have diverged and cause behavioral difference** — never merely to make a file shorter.
  **The v24 `<=1,100` L ceiling is retracted in v27:** no audit, gate, review or roadmap check may flag
  module length, and no wave may be planned around a LOC quota.
- **Governance is not negotiable.** Independent read-only verdicts, no self-approval, human-only
  `needs_you`, append-only open-scope messages, read-only (`?mode=ro`) GET routes, close as a
  verification gate.

## Where the detail lives

| Doc | What it answers |
|---|---|
| [`docs/v25/plan.md`](v25/plan.md) | How `v0.25.0` got to green: plugin-only core, module splits, install matrix, red team, E2E, packaging |
| [`docs/v25/release-gate.md`](v25/release-gate.md) | The exact command and the exact rows the gate scores, including the one accepted exception |
| [`docs/v26/AUTONOMIC-SWARM-PLAN.md`](v26/AUTONOMIC-SWARM-PLAN.md) | Waves 1–4: mechanics, module map, targets, stop conditions, acceptance evidence |
| [`docs/v26/README.md`](v26/README.md) | Short index into the v26 plan |
| [`docs/v27-discovery/README.md`](v27-discovery/README.md) | The v27 discovery plan: entry/exit gates, domains, deliverables, read-only rules |
| [`docs/v27-discovery/QUESTION-BANK.md`](v27-discovery/QUESTION-BANK.md) | The 120-question, 12-domain discovery bank and agent prompt |
| [`docs/v27/README.md`](v27/README.md) | The v27 engine-perfection wave map, hard invariants and read order |
| [`docs/v27/IMPLEMENTATION-LOG.md`](v27/IMPLEMENTATION-LOG.md) | Per-wave evidence skeleton: scope, owner, files, tests, CI, status |
| [`docs/v28/README.md`](v28/README.md) | The v28 in-development wave map, hard invariants and read order |
| [`docs/v28/V28-MASTER-PLAN.md`](v28/V28-MASTER-PLAN.md) | The full v28 master engineering and orchestrator plan (Waves 28.0–28.23) |
| [`docs/v28/IMPLEMENTATION-LOG.md`](v28/IMPLEMENTATION-LOG.md) | Per-wave v28 evidence: scope, commit, tests, CI, status |
| [`docs/VERSION-MAP.md`](VERSION-MAP.md) | Legacy major-version labels mapped to canonical pre-1.0 tags |
| [`docs/ARCHITECTURE.md`](ARCHITECTURE.md) | How the current system is built |
| [`docs/BOARD-API.md`](BOARD-API.md) | Board API v3 contract the desktop cockpit consumes |
| [`docs/PROFILES.md`](PROFILES.md) | Role profiles and capability flags the elastic sizing builds on |
