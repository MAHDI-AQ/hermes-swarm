# v28 — master plan

> **Status: in progress — Wave 28.0 is `done`.** Branch `v28-master`, cut from `d1bdff5` (the post-tag
> documentation head of `v27-engine-perfection`; the `v27.0.0` tag itself is `5aad76d`). Wave `28.0` (the
> `v27` residual closure, harness and CI truth gates) landed at `d46ab78` with CI-driven fixes through
> `63c94f7`, and its CI run [`49234907483`](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/49234907483)
> is 8/8 green. `Wave 28.1` (SDK foundation, landing `ba49c35`), `Wave 28.2` (lean companion
> ecosystem bridges, landing `9951340`), `Wave 28.3` (`.swarm/` project architecture, 3-layer
> cascade and Topic Spaces, landing `794c6cd`), `Wave 28.4` (3-tier file-backed cognitive brain
> and lease fold-up, landing `3c75d89`), `Wave 28.5` (long-horizon focus and anti-drift engine,
> `c4e0832`), `Wave 28.6` (pyramid/room interaction modes, Primary concierge and `/swarm help`
> QoL, landing `f892e7d`), `Wave 28.7` (Board 2.0 inter-agent `@mention` bus, scoped channels, side
> huddles, reactions and live interrupts, landing `72c2732`), `Wave 28.8` (Orchestration 2.0, merge `c8314b3` of
> `95069cb`), `Wave 28.11` (verification postures, rubrics, anti-slop, forensics and doc auditor, merge `5930574` of
> `94a4d04`), `Wave 28.12` (SSH devbox, SE/DevOps cores, merge `9a1e204` of `6e8f030`), `Wave 28.17` (SkillsBench L3
> standard, surgical router and paired eval, merge `9061b65` of `1852d24`), `Wave 28.13` (wiki institutional memory
> and metacognitive self-healing, merge `4b7999e` of `3ae5b03`) and `Wave 28.15` (anti-entropy hygiene core, merge
> `03643a4` of `8ffe85b`) are `in progress` in this tree — locally verified, awaiting
> their own pushed CI runs; `Waves 28.9`, `28.10`, `28.14` and `28.16`–`28.23` are `not started`. The version carriers still read `27.0.0`, and
> there is **no `v28.0.0` tag, no GitHub Release and no marketplace listing**. Results live only in
> [`IMPLEMENTATION-LOG.md`](IMPLEMENTATION-LOG.md) — if a wave is not recorded there with its commit, its
> CI run and its command output, it did not happen.

**Source plan:** [`V28-MASTER-PLAN.md`](V28-MASTER-PLAN.md) — the complete, unified `v28.0` master
engineering and orchestrator execution plan (`Wave 28.0` through `Wave 28.23`), reconciled against the
shipped `v27.0.0` baseline. It is authoritative: waves, pod table, the ten non-negotiable laws and the
twelve-item sign-off checklist are all in it. [`v28.md`](v28.md) is the plan exactly as received, kept for
provenance only; **it is not authoritative** when the two differ.

**Horizon and gate:** [`docs/ROADMAP.md`](../ROADMAP.md) carries the v28 row, the standing constraints that
outrank any feature in this plan, and the v27 history it sits on.

---

## The sequential rule

**No wave starts until the previous wave's landing commit has its own pushed green CI run.** One wave per
landing commit (`feat(v28.N): …`), never two waves in one unverified commit, and never a wave row advanced
on local tests alone. The wave order is fixed:

`28.0 → 28.1 → 28.2 → 28.3 → 28.4 → 28.5 → 28.6 → 28.7 → 28.8 → 28.9 → 28.10 → 28.11 → 28.12 → 28.13 → 28.14 → 28.15 → 28.16 → 28.17 → 28.18 → 28.19 → 28.20 → 28.21 → 28.22 → 28.23`

Inside each wave the plan's five-stage orchestrator loop applies: pre-wave scout, parallel specialist pod
dispatch over disjoint file claims, `@chore` hygiene and bundle rebuild, blinded combined-tree verification,
then the wave commit + push + recorded CI receipt. The pod table (`@bus_schema_specialist`,
`@runner_hooks_specialist`, `@domain_engine_specialist`, `@surface_ui_specialist`, `@chore_integrator`,
`@blinded_wave_verifier`) and each pod's owned paths are in
[§0.1 of the plan](V28-MASTER-PLAN.md#01-how-the-orchestrator-agent-must-execute-this-master-plan).

## Hard invariants

A wave that breaks any row is rejected regardless of what it buys. These hold for all twenty-four waves and
are restated, with more detail, in [§0.2 of the plan](V28-MASTER-PLAN.md#02-ten-non-negotiable-architectural--marketplace-laws).

| Invariant | What it means | Oracle |
|---|---|---|
| **Exactly nine public tools** | `PUBLIC_HIVE_TOOL_NAMES` stays `hive_scope`, `hive_spawn`, `hive_post`, `hive_inbox`, `hive_memory`, `hive_artifact`, `hive_task`, `hive_review`, `hive_submit`, disjoint from the bridge's 7 `swarm_*` tools. New capability is an `action` enum value, a gateway route under `/api/plugins/hermes-swarm/`, or a `/swarm <subcommand>` — never a tenth tool. | `python scripts/check_tool_namespaces.py --ours packages/plugin/plugin.yaml` |
| **100% plugin-only** | Zero edits to `hermes-agent` core, zero import of or coupling to `antigravity-hermes-bridge`, zero runtime monkeypatching of `AIAgent`, core modules, `sys.modules` or `subprocess.Popen.__init__`. Host capability is feature-detected with a stock-host fallback. | `git ls-files` (no core/bridge files); import and patch scan under `packages/` |
| **Additive persistence** | At the v28 cut the schema was v9; `Wave 28.7` (Board 2.0) adds the v10 `message_reactions` table and additive message columns, and `Wave 28.8` adds the v11 `workstreams` table, and `Wave 28.10`/`Wave 28.16` add the v12 `reviews` columns and `rsi_mutations` table, so the current `SCHEMA_VERSION` is `12` while `LINEAGE_SCHEMA_VERSION` stays `2`; the board API is `"v": 3` and only gains keys. A wave bumps the schema version **only** when it actually changes `store_schema.py`, and the log names that wave — never a schema claim in docs or a tag message without the DDL change. | `python -c "import store_schema as s; print(s.SCHEMA_VERSION, s.LINEAGE_SCHEMA_VERSION)"`; `git diff --stat` on `store_schema.py` |
| **`0 = unlimited`** | Every numeric ceiling and soft target passes through `path_utils.clamp_nonneg_int(..., allow_zero_unlimited=True)` / `clamp_nonneg_float(...)`, so `0` disables it completely — no division by zero, no error, no false block. | The universal `0 = unlimited` check in `SwarmBench v28` (scenario 45) |
| **No line-count quotas** | The v24 `<=1,100` L ceiling stays retracted: no module cap, no LOC-reduction target, no wave planned around "delete N lines", and no chopping of cohesive modules into shims. New modules exist only for the cohesive subsystems this plan names. | Review rule; `docs/ROADMAP.md` standing constraints |
| **Single-user sovereign power tool** | No multiplayer co-editing CRDTs, guest tunnels, wallets, whiteboards, BI engines or chat-app reskins. The native Mission Control `Board` design language (`08-board.js`, `--ui-*` host tokens) is preserved in full, and no consumer-chat product name appears in code, filenames, skills, prompts or UI strings. | Desktop SSR + headless-Chromium checks; board UI tests |
| **Zero write-only plumbing** | Every table column, `.swarm/` file, config key, message kind, CLI command and UI control has both a live writer and a live runtime reader, proven end to end. | The wave's `test_v28_NN_*.py` plus the full suite |
| **Verification independence** | Author ≠ judge, owner ≠ judge, read-only judges in a detached candidate/integrate worktree, human-only `needs_you` minting, `?mode=ro` read endpoints, close-as-a-gate. | `pytest packages/plugin/tests -q` (verification, review and gate families) |
| **Fail-safe handlers** | Every tool handler catches its own exceptions and returns a JSON string; hooks, commands, middleware and RPC callbacks accept `**kwargs` and are no-ops without a swarm. | Tool-schema and hook contract tests |
| **Sequential CI truth** | Each wave commit is pushed and measured on its own SHA before the next wave starts; the run id is recorded in the log. | [`IMPLEMENTATION-LOG.md`](IMPLEMENTATION-LOG.md) rows |

## Wave sequence

Statuses are the honest value for this tree: `28.0` is measured by its own CI run; `28.1` through `28.7`
are locally verified `in progress` landings; every later wave is `not started`. The theme is a pointer; the binding scope,
exit gate and pod dispatch for each wave are in
[the plan](V28-MASTER-PLAN.md#0-master-orchestrator-playbook-subagent-dispatch--non-negotiable-engineering-laws).

| Wave | Theme | Status |
|---|---|---|
| **28.0** | `v27.0.0` residual closure, Python 3.14 / harness cleanup, CI truth gates | `done` — CI run `49234907483`, 8/8 green |
| **28.1** | Official Hermes Plugin SDK and marketplace foundation | `in progress` — landing `ba49c35`, local verification only |
| **28.2** | Lean companion ecosystem bridges (quota, delegation, `ctx.llm`, ACP) | `in progress` — local verification only, awaiting pushed CI run |
| **28.3** | `.swarm/` project architecture, 3-layer config cascade, Topic Spaces | `in progress` — landing `794c6cd`, local verification only |
| **28.4** | 3-tier file-backed cognitive brain and lease fold-up | `in progress` — landing `3c75d89`, local verification only |
| **28.5** | Long-horizon focus and anti-drift engine | `in progress` — landing `c4e0832`, local verification only |
| **28.6** | `pyramid` default vs. `room` opt-in, Primary concierge | `in progress` — landing `f892e7d`, local verification only |
| **28.7** | Board 2.0: `@mentions`, scoped channels, huddles, interrupts | `in progress` — landing `72c2732`, local verification only |
| **28.8** | Orchestration 2.0: coupling-aware scaling, workstreams, bounties | `in progress` — merge `c8314b3` of `95069cb`, local verification only |
| **28.9** | The 12 canonical orchestration topologies, `critical_steps` telemetry | not started |
| **28.10** | Dynamic role casting, universal workflow runner, dissent protection | not started |
| **28.11** | 4-posture verification, anti-slop, document craft | `in progress` — merge `5930574` of `94a4d04`, local verification only |
| **28.12** | Software engineering, Direct-SSH devbox, CI/DevOps enforcers | `in progress` — merge `9a1e204` of `6e8f030`, local verification only |
| **28.13** | Compiled `.swarm/wiki/`, `taste.md`, metacognitive self-healing | `in progress` — merge `4b7999e` of `3ae5b03`, local verification only |
| **28.14** | Memory security (`ASI06`), `.swarmpack` quarantine, cost shield | not started |
| **28.15** | Anti-entropy, anti-literalism, `/swarm hygiene` | `in progress` — merge `03643a4` of `8ffe85b`, local verification only |
| **28.16** | The Steward Guild: 6 `@warden`-governed RSI roles | not started |
| **28.17** | `SkillsBench` `L3` skills and the `/swarm eval` ablation evaluator | `in progress` — merge `9061b65` of `1852d24`, local verification only |
| **28.18** | `AX v2`, tools `v2`, skills `v2`, middleware and hooks `v2` | `in progress` — merges `84cc8a7` (28.18A) + `80fa5c3` (28.18B), local verification only |
| **28.19** | Radix cross-agent 3-strata prefix KV-cache optimization | `in progress` — merge `4f0f76a` of `60b4134`, local verification only |
| **28.20** | Zero-fatigue review UX, diff workbench, visual outbox | not started |
| **28.21** | Native single-user surfaces: `GET /ui`, gateway, Kanban, RTL | not started |
| **28.22** | Marketplace validation and catalog admission gate | not started |
| **28.23** | `.swarmpack` gallery, `SwarmBench v28` (46 scenarios), `v28.0.0` release | `in progress` — 28.23A packs merge `056573b`, 28.23B SwarmBench 46 merge `58bae04` + integration `3a7876f`; live lab FAIL blocks release `0.28.0` |

Recorded: `Wave 28.0`–`Wave 28.8`, `28.11`–`28.13`, `28.15`, `28.17`, `28.18` and `28.19` are logged
in [`IMPLEMENTATION-LOG.md`](IMPLEMENTATION-LOG.md); no code, config or version has moved off `27.0.0`
(schema moved to v10 in Wave 28.7, v11 in Wave 28.8 and v12 in Waves 28.10/28.16) and no wave has a
pushed green CI run for its 28.1/28.2/28.3/28.4/28.5/28.6/28.7/28.8/28.11/28.12/28.13/28.15/28.17/28.18/28.19
landing yet.

## Read order

1. [`docs/ROADMAP.md`](../ROADMAP.md) — the v28 horizon row and the standing constraints.
2. [`V28-MASTER-PLAN.md`](V28-MASTER-PLAN.md) §0 — the orchestrator loop, the pod table and the ten laws.
3. The wave you are about to build — its scope, blueprint and verification gate.
4. [`IMPLEMENTATION-LOG.md`](IMPLEMENTATION-LOG.md) — the row for the wave you are building and the row
   for the previous wave (whose green run is your entry gate).

## Not in v28

- A tenth public tool, any host-core edit, any dependency on `antigravity-hermes-bridge`, or any
  monkeypatched core callable.
- A Board API version bump or a non-additive schema change; `SCHEMA_VERSION` moves only with real DDL.
- Multiplayer/consumer-app surface area: co-editing CRDTs, guest tunnels, wallets, whiteboards, BI
  engines, chat-bubble redeskins.
- Work started before its wave: no wave's code lands early, behind a flag or in a "prep" commit.
