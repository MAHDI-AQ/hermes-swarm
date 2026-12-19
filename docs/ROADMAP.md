# Roadmap — `hermes-swarm`

Durable horizon index. This page says **what ships next, in what order, and behind which gate**. It is
the only roadmap; sprint detail lives in the per-release plans it links to.

| Horizon | Scope | Status | Gate to cross | Plan |
|---|---|---|---|---|
| **v25.0.0** | Production-readiness: 100% plugin-only core, separation-of-concerns splits, real 3-OS install matrix, security red team, scenario E2E, marketplace packaging | **tagged `v25.0.0` at `d13d2d5`**; gate PASS with one accepted P1 exception (OS-02); no GitHub Release | `python scripts/audit_score.py` exits `0` over the 13 final domain packages | [`docs/v25/plan.md`](v25/plan.md), [`docs/v25/release-gate.md`](v25/release-gate.md) |
| **v25.1** | Invisible plumbing: path virtualization, implicit human claims, event-driven claim waits, auto-oracles and in-submit verification | **Rolled into `v26.0.0`; no separate tag** — Wave 1 landed on `v25.1-invisible-plumbing` at `a7df413` and ships in the `v26.0.0` tag | Wave 1 exit targets in SwarmBench: rows 1–3 and 9 green (**15/15** bench) | [`docs/v26/AUTONOMIC-SWARM-PLAN.md`](v26/AUTONOMIC-SWARM-PLAN.md#wave-1-v251-invisible-plumbing-and-workspace-virtualization) |
| **v25.2** | Cross-session memory, dual-database lifecycle sync, host/environment resilience (updates, MCP tools, provider outages, sleep, non-git folders) | **Rolled into `v26.0.0`; no separate tag** — Wave 2 landed on `v25.1-invisible-plumbing` at `9e26719` and ships in the `v26.0.0` tag | Wave 2 exit targets in SwarmBench: rows 4–7 green (**15/15** bench) | [`docs/v26/AUTONOMIC-SWARM-PLAN.md`](v26/AUTONOMIC-SWARM-PLAN.md#wave-2-v252-cross-session-memory-dual-database-sync-and-host-resilience) |
| **v26.0** | Elastic auto-sizing, autonomic failure reshaping, reversible landing, proof capsules, repo flywheel | **tagged [`v26.0.0`](https://github.com/MAHDI-AQ/hermes-swarm/tree/v26.0.0)** — annotated tag on the release commit; CI-green on all five jobs; SwarmBench `15/15`; no open production gaps; **no GitHub Release and no marketplace listing** | Wave 3/4 exit targets; SwarmBench `15/15` green | [`docs/v26/AUTONOMIC-SWARM-PLAN.md`](v26/AUTONOMIC-SWARM-PLAN.md#wave-3-v260-elastic-auto-sizing-autonomic-self-healing-and-reversibility) |
| **v27.0** | Engine perfection across three layers: verification ground truth (judges test the real candidate/integrated tree), agent experience (tools, skills, MCP, context, topologies, models) and user experience (CLI/SSH parity, Cockpit hardening, fast tests) | **tagged `v27.0.0` at `5aad76d`** — annotated tag object `08c9372`, pushed and read back on `origin`, peels to `5aad76d`; the tagged tree is CI run `49189565557`, six jobs green, SwarmBench `15/15`; post-tag documentation commits follow it (`ec91377`, `03e994f`, `b1bd28b`, then docs corrections); **no GitHub Release and no marketplace listing** | Waves 1–5 each landed with its own recorded evidence in the implementation log; CI runs the unit suite on three OSes, the desktop build/SSR/browser checks and `check_tool_namespaces.py`; SwarmBench `15/15` | [`docs/v27/README.md`](v27/README.md), [`docs/v27/IMPLEMENTATION-LOG.md`](v27/IMPLEMENTATION-LOG.md) |
| **v27 discovery** | Read-only 120-question universal-harness discovery: 12 domains across tools, topologies, projects, context, models, silent bugs, friction, lifecycle, verification, UX, observability and simplification | **discovery complete** — three reports, the merged scorecard and the executive summary are in the directory and are the evidence base for the v27.0 plan; both entry gates were closed before it ran | 120/120 answered with `file:line` evidence; 3 reports + scorecard returned to the external consultant | [`docs/v27-discovery/README.md`](v27-discovery/README.md), [`QUESTION-BANK.md`](v27-discovery/QUESTION-BANK.md) |
| **v28.0** | All-worlds orchestration engine: `v27` residual closure, official Hermes Plugin SDK foundation, `.swarm/` project architecture and 3-tier file brain, all 12 industry topologies, Direct-SSH devbox and CI/DevOps enforcers, memory immunity, Steward RSI, `SkillsBench` skills, Radix prefix KV engineering and marketplace readiness | **tagged [`v0.28.0`](https://github.com/MAHDI-AQ/hermes-swarm/tree/v0.28.0) at the release commit (R1)** on `v28-master`, GitHub Release `v0.28.0` published (non-draft), marketplace listing not yet submitted; all waves `28.0`–`28.23` are landed, SwarmBench v28 is `46/46` PASS, and the real-model WSL live lab is **PASS** | Each wave lands alone: its commit pushed and green on its own CI run before the next wave starts, recorded in the implementation log; the release gate is the 12-item sign-off checklist, `SwarmBench v28` `46/46`, and a fresh green real-model WSL live-lab run | [`docs/v28/README.md`](v28/README.md), [`docs/v28/V28-MASTER-PLAN.md`](v28/V28-MASTER-PLAN.md) |
| **v29.0** | Proportional excellence: per-seat FinOps forensics, zero-token Python baton and runner stall fixes, Silent Craftsman workers, Primary-led cognitive dispatch with verbatim source pinning, obligation-falsifying verification and cohesion, complete live `v0.28` hook wiring, and the anti-overfitting four-archetype generalization benchmark | **released `v0.29.0`** — annotated tag `v0.29.0` on release commit R1 `6cb41cf` on `v28-master` (merge of `release/0.29.0` `17d2173`), CI run `50415780589` 8/8 green, GitHub Release published non-draft; waves `29.0`–`29.5` landed with pushed green 8/8 CI runs, all five benchmark instruments frozen and validated, marketplace checklist **35/36 PASS**; **Wave 29.6 benchmark WAIVED (not passed)** — attempts produced no valid paired evidence, no judge engaged, H1–H4 not confirmed (`docs/v29/GENERALIZATION-BENCHMARK-RESULTS.md`); catalog draft pinned to R1 at R2 | Wave 29.6 benchmark waived with disclosed gap (not passed); the plan's eight-item sign-off checklist with item 7 explicitly waived; clean tagged release with 8/8 CI, doctor/validate and `verify_doc_truth.py` green | [`docs/v29/README.md`](v29/README.md), [`docs/v29/V29-PROPORTIONAL-EXCELLENCE-PLAN.md`](v29/V29-PROPORTIONAL-EXCELLENCE-PLAN.md), [`docs/v29/GENERALIZATION-BENCHMARK-PROTOCOL.md`](v29/GENERALIZATION-BENCHMARK-PROTOCOL.md), [`docs/v29/GENERALIZATION-BENCHMARK-RESULTS.md`](v29/GENERALIZATION-BENCHMARK-RESULTS.md), [`docs/v29/COMPLETION-REPORT.md`](v29/COMPLETION-REPORT.md) |
| **SwarmBench** | Continuous end-to-end verification suite: 10 scripted scenarios in v26, 15 in v27, 46 in v28, deterministic mock model in CI, real models in release labs | **implemented and green** — `15/15` in the `v27.0.0` tag and **`46/46` PASS, 0 production gaps** on `v28-master` (`docs/v28/receipts/swarmbench-v28.23b-46-3a7876f.json`); CI runs it and uploads the records; **grows with every wave** | 46/46 scenarios green on the release candidate plus a green real-model live lab | [`docs/v28/README.md`](v28/README.md), [`docs/SWARMBENCH.md`](SWARMBENCH.md) |

## The one rule

**No v26 code before the `v25.0.0` tag.** Both tags now exist: `v25.0.0` is an annotated tag at
`d13d2d5` on `v25-production-readiness`, cut from a green gate, and `v26.0.0` is an annotated tag on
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
  tag is the artifact: install from `git checkout v25.0.0`.
- Waves 1–4 all landed on `v25.1-invisible-plumbing` (`a7df413`, `9e26719`, `717da95`, plus SwarmBench)
  and are cut together as the annotated tag `v26.0.0`; neither wave carries a separate tag. The planned
  `v25.2-dual-store` and `v26-autonomic-lifecycle` branches were never cut.
- Wave 1 evidence: `v25.1-invisible-plumbing` at `a7df413`, CI run `48985019000` green on all five
  jobs (Windows 1149/19, macOS 1144/24, Linux 1143/25; local 1151/17). **Rolled into `v26.0.0`; no
  separate `v25.1` tag.**
- Wave 2 evidence: `9e26719` on `v25.1-invisible-plumbing`, CI run `49000572842` green on all five
  jobs (Windows 1221/19, macOS 1216/24, Linux 1215/25; local 1223/17). **Rolled into `v26.0.0`; no
  separate `v25.2` tag.**
- v26.0 evidence: the annotated tag [`v26.0.0`](https://github.com/MAHDI-AQ/hermes-swarm/tree/v26.0.0)
  marks the release commit on `v25.1-invisible-plumbing`; that tagged tree is CI-green on all five jobs
  (Windows, macOS, Linux, host-doctor, docs), SwarmBench is `15/15` and no production gap is open.
  **No GitHub Release and no marketplace listing** — the tag is the artifact.
- **v27 discovery was gated on `v26.0` being closed and tagged, and that gate is now met.** It is a
  read-only 120-question
  audit; it edits no runtime code and fixes nothing. Its three reports and scorecard are the evidence
  base for the external consultant's v27 master plan.
- **v27 is tagged: `v27.0.0` at `5aad76d`.** Branch `v27-engine-perfection` was cut from `4d85bad` on
  top of the `v26.0.0` tag (`5e80efb`). The governing plan is the consultant specification in
  [`docs/consultation/v27.md`](consultation/v27.md), indexed by [`docs/v27/README.md`](v27/README.md);
  every wave records its own evidence in [`docs/v27/IMPLEMENTATION-LOG.md`](v27/IMPLEMENTATION-LOG.md).
  Nothing outside that log may be described as done. The annotated tag object `08c9372`
  (`08c9372b6972e7335b9dcf72afcb717d0ccdbb9d`) was pushed to `origin` and reads back as
  `08c9372` → `5aad76d` (`5aad76d8494d0cd96eb57eee0ef50c8fe1e9065e`); the tagged tree is CI run
  `49189565557` with all six jobs green. Documentation commits follow the tag — `ec91377` (tag and
  tagged-run receipt), `03e994f` (desktop counts), `b1bd28b` (completion report), then the docs
  corrections — so `git describe` prints `v27.0.0-<n>-g<sha>` on any head after the tag while
  `git rev-parse 'v27.0.0^{commit}'` still answers `5aad76d`. **No GitHub Release and no marketplace listing** — the tag is the artifact.
  Deferrals stay named in the log (the `FRIC-03/04/05/07` friction fixes, the live `MOD-05` classifier
  caller, and the three trees with no CI run at their own SHA). The tag message's
  "Additive persistence 9 → 10" line is stale — the schema stayed at v9 with no v27 migration; Wave 28.7 later bumped the current schema to v10. See the
  erratum in [`docs/v27/README.md`](v27/README.md).
- **v28 release `0.28.0` is tagged `v0.28.0` at the release commit (R1) on `v28-master`**, and the
  GitHub Release `v0.28.0` is published (non-draft); no marketplace listing is submitted yet.
  `v28-master` was cut from `d1bdff5`, the post-tag documentation head of `v27-engine-perfection`
  (`v27.0.0` itself is `5aad76d`). The governing plan is
  [`docs/v28/V28-MASTER-PLAN.md`](V28-MASTER-PLAN.md), indexed by [`docs/v28/README.md`](v28/README.md),
  with per-wave evidence in [`docs/v28/IMPLEMENTATION-LOG.md`](v28/IMPLEMENTATION-LOG.md). Waves
  `28.0`–`28.23` are all landed; the release commit's green CI run measures the integrated tree.
  Version carriers read `0.28.0`, `SCHEMA_VERSION` is `12` after Waves 28.10/28.16 (v11 in Wave
  28.8, v10 in Wave 28.7; the v27 schema stayed at v9), SwarmBench v28 is `46/46` PASS, and the
  real-model WSL live lab is **PASS** (`docs/v28/live-lab-report.md`).
  The v27 record above is unchanged by this row.
- **v29 release `0.29.0` is released** — annotated tag `v0.29.0` on release commit R1
  `6cb41cf2f1356a521be162d6aea03ab3675157d8` on `v28-master` (merge of `release/0.29.0`
  `17d2173` into `v28-master`), CI run `50415780589` 8/8 green, GitHub Release published
  non-draft at <https://github.com/MAHDI-AQ/hermes-swarm/releases/tag/v0.29.0>; the catalog
  draft is pinned to R1 at R2. Waves `29.0`–`29.5` are landed with pushed
  green 8/8 CI runs. **Wave 29.6's anti-overfitting generalization benchmark is WAIVED (not
  passed):** all five instruments were frozen and validated and attempts were executed, but no
  valid paired Arm A / Arm B evidence exists, no judge was engaged, H1–H4 are not confirmed, and
  the release makes no benchmark-result claim — see
  [`docs/v29/GENERALIZATION-BENCHMARK-RESULTS.md`](v29/GENERALIZATION-BENCHMARK-RESULTS.md) and
  [`docs/v29/COMPLETION-REPORT.md`](v29/COMPLETION-REPORT.md). The governing plan is
  [`docs/v29/V29-PROPORTIONAL-EXCELLENCE-PLAN.md`](V29-PROPORTIONAL-EXCELLENCE-PLAN.md), indexed
  by [`docs/v29/README.md`](v29/README.md), with per-wave evidence in
  [`docs/v29/IMPLEMENTATION-LOG.md`](v29/IMPLEMENTATION-LOG.md) and the pre-registered benchmark
  in [`docs/v29/GENERALIZATION-BENCHMARK-PROTOCOL.md`](v29/GENERALIZATION-BENCHMARK-PROTOCOL.md).
  Version carriers read `0.29.0`, `SCHEMA_VERSION` stays `12`, `LINEAGE_SCHEMA_VERSION` stays
  `2`, Board API stays `"v": 3`, and the marketplace checklist is `35/36` PASS (row 33 open).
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
| [`docs/v25/plan.md`](v25/plan.md) | How `v25.0.0` got to green: plugin-only core, module splits, install matrix, red team, E2E, packaging |
| [`docs/v25/release-gate.md`](v25/release-gate.md) | The exact command and the exact rows the gate scores, including the one accepted exception |
| [`docs/v26/AUTONOMIC-SWARM-PLAN.md`](v26/AUTONOMIC-SWARM-PLAN.md) | Waves 1–4: mechanics, module map, targets, stop conditions, acceptance evidence |
| [`docs/v26/README.md`](v26/README.md) | Short index into the v26 plan |
| [`docs/v27-discovery/README.md`](v27-discovery/README.md) | The v27 discovery plan: entry/exit gates, domains, deliverables, read-only rules |
| [`docs/v27-discovery/QUESTION-BANK.md`](v27-discovery/QUESTION-BANK.md) | The 120-question, 12-domain discovery bank and agent prompt |
| [`docs/v27/README.md`](v27/README.md) | The v27 engine-perfection wave map, hard invariants and read order |
| [`docs/v27/IMPLEMENTATION-LOG.md`](v27/IMPLEMENTATION-LOG.md) | Per-wave evidence skeleton: scope, owner, files, tests, CI, status |
| [`docs/v28/README.md`](v28/README.md) | The v28 wave sequence, hard invariants and read order (`v28-master`, in progress) |
| [`docs/v28/V28-MASTER-PLAN.md`](v28/V28-MASTER-PLAN.md) | The complete `v28.0` master plan: waves `28.0`–`28.23`, pod table, ten laws, sign-off checklist |
| [`docs/v28/IMPLEMENTATION-LOG.md`](v28/IMPLEMENTATION-LOG.md) | Per-wave record for v28: scope, status, commit, CI run, tests |
| [`docs/v29/README.md`](v29/README.md) | The v29 wave sequence, invariants, benchmark protocol index, results and released status |
| [`docs/v29/V29-PROPORTIONAL-EXCELLENCE-PLAN.md`](v29/V29-PROPORTIONAL-EXCELLENCE-PLAN.md) | The complete `v29.0` plan: waves `29.0`–`29.6`, pod table, sign-off checklist |
| [`docs/v29/GENERALIZATION-BENCHMARK-PROTOCOL.md`](v29/GENERALIZATION-BENCHMARK-PROTOCOL.md) | Pre-registered four-archetype benchmark protocol and validated instrument registry |
| [`docs/v29/IMPLEMENTATION-LOG.md`](v29/IMPLEMENTATION-LOG.md) | Per-wave record for v29: scope, status, commit, CI run, tests |
| [`docs/ARCHITECTURE.md`](ARCHITECTURE.md) | How the current system is built |
| [`docs/BOARD-API.md`](BOARD-API.md) | Board API v3 contract the desktop cockpit consumes |
| [`docs/PROFILES.md`](PROFILES.md) | Role profiles and capability flags the elastic sizing builds on |
