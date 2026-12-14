# v28 implementation log

The only place where v28 work is recorded. A row is filled from a command that ran in this tree, or it
stays empty. **No row may claim a status this file cannot support with a command, a commit and a CI run
id.**

## The sequential rule

**No wave starts until the previous wave's landing commit has its own pushed green CI run.** The order is
fixed — `Wave 28.0` → `Wave 28.23`, one wave per landing commit, never two waves in one unverified commit.
A wave's row is complete only when all five cells are filled: the wave commit SHA, the CI run that
measured **that exact SHA**, the tests that ran, and a status that matches them. A tree that is green
locally but unpushed is `in progress`, never `done`.

Plan and invariants: [`README.md`](README.md) · [`V28-MASTER-PLAN.md`](V28-MASTER-PLAN.md) ·
[`docs/ROADMAP.md`](../ROADMAP.md).

## Wave status

`Status` is one of `not started` (no work in this tree), `in progress`, `blocked` (the same cell names the
blocker and the next action), `done`. `Commit`, `CI run` and `Tests` are `—` until a wave produces them;
files that appear in the working tree without an evidence row do not change a status.

| Wave | Scope | Status | Commit | CI run | Tests | Notes |
|---|---|---|---|---|---|---|
| **28.0** | `v27.0.0` residual closure: live `MOD-05` `child_turn` caller, `FRIC-03/04/05/07`, `TOOL-06` dev-server daemon reaping on leased ports, `OBS-09` metric write sites, local Python 3.11–3.14 zero-deselect `pytest -n auto`, and CI truth gates | not started | — | — | — | First wave; starts from the `v27.0.0` tag at `5aad76d` plus the post-tag documentation commits (`d1bdff5`). |
| **28.1** | Official Hermes Plugin SDK foundation: manifest v2, `hermes_yaml`, `open_persistence_reader`, `ctx.register_session_env`, `resolve_agent_cwd`, `conversation_id` bindings, zero core/`Popen` monkeypatching, Catalog Rules 6/8/9/11/12 | not started | — | — | — | — |
| **28.2** | Lean companion ecosystem bridges: `rarf/hermes-quota-plugin` quota cache and paused-timer automatic wake, `NousResearch/advanced-delegation` route/profile reuse, `ctx.llm` micro-calls, worktree-clamped `agent.acp_client`, `15%` `@verifier` budget reserve | not started | — | — | — | — |
| **28.3** | `.swarm/` project architecture, 3-layer config cascade (`Global → Project → Run`) with mtime hot-reload, folderless "Topic Spaces", Ghost Mode leaving zero files in `project_root` | not started | — | — | — | — |
| **28.4** | 3-tier file-backed cognitive brain and lease fold-up: single-writer `NORTH_STAR.md` / `PLAN.json`+`FOCUS.md` / `workstreams/<ws>/` / `leases/<step>/`, stateless helpers, zero dead lease directories after `scope_close` | not started | — | — | — | — |
| **28.5** | Long-horizon focus and anti-drift: recency-window goal recitation, shift-handover rituals (`HANDOVER.md` + `ledger.json`), zero-progress spin detection, `0 = unlimited` on every threshold, zero command-count blocks on productive SSH work | not started | — | — | — | — |
| **28.6** | Dual human interaction modes (`pyramid` default, `room` opt-in), Primary concierge, `/swarm help`/`suggest`/`init`/`dry-run` via `ctx.ask_choice` | not started | — | — | — | — |
| **28.7** | Board 2.0: inter-agent `@mention` bus, zero-wake `cc:`, mid-turn `⚠️ discovery_alert` steer, collapsed side huddles, zero-token reactions, 100% `BoardCard` UI preserved | not started | — | — | — | — |
| **28.8** | Orchestration 2.0: coupling-aware scaling, first-class workstreams, contracts, Open Bounty racing, shared Turn-0 context pack, `@chore` pit crew, partial harvest | not started | — | — | — | — |
| **28.9** | The 12 canonical industry orchestration topologies over one graph runtime, `CriticalSteps` and `parallel_speedup_factor` telemetry | not started | — | — | — | — |
| **28.10** | Dynamic role casting over 5 safe skeletons, universal `.swarm/workflows/*.yaml` runner extending `v27` `TOPO-10`, commit-before-read `blind_round` and protected minority dissent | not started | — | — | — | — |
| **28.11** | Universal 4-posture verification, co-evolving rubrics, `anti_slop` + `/swarm learn-voice`, `forensics`, `prose_math`, pure-stdlib `.xlsx`/`.docx`/`.pptx` file auditor | not started | — | — | — | — |
| **28.12** | Software engineering core, Direct-SSH remote devbox mode (`(ssh_host, remote_relpath)` claims, `ControlMaster` opts, remote `evidence_cmd`), and CI/DevOps enforcers (Red-first TDD, IaC-to-Outbox, port-leased Compose teardown) | not started | — | — | — | — |
| **28.13** | Compiled `.swarm/wiki/` institutional memory, `taste.md`, metacognitive self-healing (contradiction alerts, extract cache, mid-flight recruitment, orthogonal pivot, silent apprentice) | not started | — | — | — | — |
| **28.14** | Memory security: `ASI06` origin trust tiers blocking untrusted-external data from durable memory, `.swarmpack` / `.swarm/tools/*` quarantine (`ASI04`), pre-flight cost shield | not started | — | — | — | — |
| **28.15** | Anti-entropy and anti-literalism: typo canonicalizer, utterance-horizon guard, keyed-slot compaction, close-time repo litter janitor, reversible `/swarm hygiene` doctor | not started | — | — | — | — |
| **28.16** | "The Steward Guild": 6 specialized `@warden`-governed RSI roles off the critical path, `<= 3%` budget, 3-run canary auto-revert | not started | — | — | — | — |
| **28.17** | `SkillsBench` skill engineering: `L3` executable standard, surgical top-2 routing, `/swarm crystallize`, paired ablation evaluator `/swarm eval` | not started | — | — | — | — |
| **28.18** | Agent experience `AX v2`: 6 seat packet composers, compaction-proof active seat capsule, 1-turn compound `hive_submit`, tools `v2`, `ctx.register_skill` skills `v2`, middleware/hooks `v2`, log distillation | not started | — | — | — | — |
| **28.19** | DeepSeek / `RadixAttention` cross-agent 3-strata prefix-tree KV-cache optimization, `cross_agent_prefix_share_pct` and `prefill_tokens_saved` telemetry | not started | — | — | — | — |
| **28.20** | Zero-fatigue review UX: anti-gold-plating gate, 🔴/🟡/🟢 attention-zone receipt, interactive diff workbench, visual outbox staging tray, `/swarm undo --external` | not started | — | — | — | — |
| **28.21** | Native single-user surfaces: standalone `GET /ui`, gateway buttons, 8-hook `Hermes Kanban`, `/blueprint` watchtowers, sandbox bursting, cross-profile repo locks, `en`/`ar` RTL locales, keyboard `a11y` | not started | — | — | — | — |
| **28.22** | Hermes Marketplace validation and packaging compliance: `verify_doc_truth.py`, `check_tool_namespaces.py --theirs`, `hermes plugins doctor --ci`, `hermes plugins validate --install-deps`, catalog entry | not started | — | — | — | — |
| **28.23** | Starter `.swarmpack` gallery (12 editable packs), `SwarmBench v28` (46 E2E scenarios), multi-domain live lab, annotated `v28.0.0` tag and catalog admission | not started | — | — | — | Final wave; needs the 12-item sign-off checklist in the plan to be fully `[x]`. |

## How a row is filled

- **Commit** — the wave's landing commit SHA on `v28-master`. A wave split into segments records the
  segment SHAs in the same cell and the wave rows in *Wave evidence* below.
- **CI run** — the run id / URL, the jobs that ran and their conclusion, for the SHA in the previous
  cell. `local only` when the commit was never pushed, which keeps the status at `in progress`.
- **Tests** — the exact command and its result line (`N passed, M skipped`, or
  `node packages/desktop/tests/surface.test.mjs` → `ALL CHECKS PASSED`). A claimed test with no command in
  the cell is not evidence.
- **Status** — `done` only when the wave's exit conditions in the plan each have a line in *Wave
  evidence* below **and** the landing commit's own run is green.

## Wave evidence

No wave has started. This section fills one subsection per wave, with the command that produced each
claim, as the wave lands.
