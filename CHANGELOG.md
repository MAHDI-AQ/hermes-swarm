# Changelog

One entry per release. Each entry names every behaviour that changed, so a
reader can tell a refactor from a semantic break.

## [0.30.0] — Zero-gap speed wave (honest trade-off release)

**Release date:** 2026-12-19. **Status:** released — annotated tag `v0.30.0` (tag object
`88b90acedf09028d7fa4aa578cbdfc98e2e37182`) peeled to release commit R1
`a9cfbd28560eec240a40f3ab4dce369d8732c421`, with a published non-draft GitHub Release
(<https://github.com/MAHDI-AQ/hermes-swarm/releases/tag/v0.30.0>). The R1 push CI run
[`50490364638`](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/50490364638) is 8/8 jobs
green after one failed Windows first attempt (SwarmBench scenario 33 cold-start timing `11.23 s`
against the `10 s` P3 cap; rerun green). R2 pins `docs/v30/plugin-catalog-entry.yaml` to R1 and
records the receipt. The earlier R1 push `50488807059` failed docs consistency/marketplace gates
because the `docs/v30` catalog DRAFT and `0.30.0` status lines were missing; fixed in R1
`a9cfbd2`.

### Changed

- **Synchronous zero-gap baton.** `hive_scope(action='launch')` defaults `wait=True` and executes
  the planned DAG in-tool (`_runner/sync_baton.py`) with an event-driven condition, returning
  closed / awaiting-human / paused / timeout payloads and `gap ≈ 0.01 s`; `/swarm wrap` notifies
  parked scopes. Wave 30.2 (`6604fb4`) bounds each wait to 300 s resumable slices below Hermes's
  observed 420 s host tool-call timeout (`next: hive_scope(action='resume', wait=True)`).
- **Deterministic parallel verification.** `_runner/parallel_verify.py` adds
  `plan_parallel_verify` / `maybe_dispatch_spec_tester` / `precompute_verify_bundle` /
  `PrecomputedVerifyBundle` packet seams; planner-created verifier steps reuse the pending
  verifier, verdict targets resolve from `depends_on`, and `hive_submit` coerces check-record
  dicts instead of rejecting `invalid_param`.
- **Lean craft + RAM-first brain.** `BrainStorageMode` defaults to ephemeral RAM with disk
  promotion on compaction/retry/coordinator/multi-wave scopes; role-projected tools (leaf gets
  `hive_submit` + blocker-only `hive_post`, judge only `hive_submit`); `hive_scope` gains
  `wait`/`detach`/`timeout_s`; finops adds union-interval `resumption_idle_gap_s` with 4-way
  token reconciliation; post-submit turn-end near is suppressed.
- **v30 benchmark harness.** Multi-slot `v30-bench` runner (`slot k` port `19200+k*20`, isolated
  WSL lab roots/TMPDIR, per-slot lock), WSL Linux hidden scoring, pure-threshold canary script.
- **Version lockstep `0.30.0`** across `plugin.yaml`, `pyproject.toml`, both skills, desktop
  `.hermes-package.json`, rebuilt `plugin.js`, and every Python manifest fallback; docs inventory
  regenerated.

### Verified evidence (honest)

- CI: staging runs `50459497200` (`436e7f3`), `50467349117` (`2bd81ba`), `50473741090` (`6604fb4`)
  all 8/8 green; clean-tree full suite 2282 passed vs baseline 2240 (same residual failure set).
- Stage 2 canary frozen run 1 (`2bd81ba`, FUZZYAPP Arm B): 59/59 hidden, 22 tools, 1 `hive_*`,
  0 rejections, gap 0.0125 s, cache 257,536, wall 303.38 s (300 s cap + 3.38 s teardown).
- Stage 3 matrix (`6604fb4`, valid pairs for all 4 archetypes, 1 blinded judge each):
  - SPECPIPE-HO: A 552.6 s/32 tools/92/92, B 846.6 s/67 tools/92/92 (1.53x wall), rubric 4.45→4.85.
  - DOSSIER20-HO: A 280.6 s/10 tools/88/90, B 1539.8 s/516 tools/89/90 (5.49x wall), rubric 5.00→5.00.
  - FUZZYAPP: A 188.2 s/14 tools/59/59, B 1190.1 s/159 tools/59/59 (6.32x wall), rubric 4.40→4.75.
  - STATEOPT: A 821.5 s/32 tools/91/91, B 2819.4 s/248 tools/91/91 (3.43x wall), rubric 4.70→5.00.
  - Hidden acceptance parity/+1 and blind rubric B≥A on all four; **wall/tool/token speed targets
    missed on all four.** Details, protocol deviations and the architectural next steps are in
    `docs/v30/GENERALIZATION-BENCHMARK-RESULTS.md` and `docs/consultation/12-v30-full-report.md`.
- Isolated install smoke (`pytest-of-mahdi/iso-hermes-home`): `install.py --verify` OK
  (`version=0.30.0, files=307`), `hermes plugins doctor hermes-swarm --ci` exit 0 (9 tools, 29
  hooks), `hermes plugins validate packages/plugin --install-deps` exit 0.

## [0.29.0] — Proportional excellence: v29 Waves 29.0–29.6

**Release date:** 2026-12-19. **Status:** released — annotated tag `v0.29.0` (tag object
`8cb55d67ddf2c8658a0857dfc2d1c1994d9af701`) peeled to release commit R1
`6cb41cf2f1356a521be162d6aea03ab3675157d8` on `v28-master` (the merge of `release/0.29.0`
`17d2173` into `v28-master`), with a published non-draft GitHub Release
(<https://github.com/MAHDI-AQ/hermes-swarm/releases/tag/v0.29.0>). The R1 push CI run
[`50415780589`](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/50415780589) is 8/8 jobs
green. R2 is the post-tag catalog-SHA and receipt commit (`docs/v29/plugin-catalog-entry.yaml`
pinned to R1). Full receipt: [`docs/v29/COMPLETION-REPORT.md`](docs/v29/COMPLETION-REPORT.md) §11. The previous
release is `v0.28.0` (annotated tag `v0.28.0` peeled to R1 `405e468`; GitHub Release published).
Waves `29.0`–`29.5` are landed and each has its own pushed green 8/8 CI run recorded in
[`docs/v29/IMPLEMENTATION-LOG.md`](docs/v29/IMPLEMENTATION-LOG.md). **Wave 29.6's
generalization benchmark is WAIVED (not passed):** instruments were frozen and validated and
attempts were executed, but no valid paired Arm A / Arm B evidence exists, no judge was engaged
and H1–H4 are not confirmed ([`docs/v29/GENERALIZATION-BENCHMARK-RESULTS.md`](docs/v29/GENERALIZATION-BENCHMARK-RESULTS.md)).
No benchmark-result claim is made here or anywhere in this release.

Release lockstep: `0.29.0` in `packages/plugin/plugin.yaml`,
`packages/plugin/pyproject.toml`, `packages/desktop/.hermes-package.json`, both bundled skill
frontmatters, the rebuilt `plugin.js` (`PLUGIN_VERSION_FALLBACK`, 32 modules, `node --check
OK`), and every Python manifest-version fallback (`_policies/config.py`, `_bus/pool.py`,
`_hooks/state.py`, `_board/room_auth.py`). `docs/ARCHITECTURE.md` §2 was regenerated with
`python scripts/verify_doc_truth.py --write`. All changes stay plugin-only:
`SCHEMA_VERSION` remains `12`, `LINEAGE_SCHEMA_VERSION` remains `2`, Board API remains
`"v": 3`, and the public surface remains the nine `hive_*` tools.

- **Wave 29.0 — Per-seat cost, token and latency forensics profiler** (`ee41d2b`, `41c0cda`,
  `bb3eacb`; CI run `50202550332` at `bb3eacb`, 8/8 green): `_bus/finops_forensics.py` records
  per-seat `tokens_in`/`tokens_out`/`cache_read`/`cache_write`/`reasoning_tokens`,
  `wall_active_s` vs `resumption_idle_gap_s`, `domain_tool_calls` vs `protocol_tool_calls`
  with `protocol_rejections_count`, and `orchestration_overhead_ratio`; `_hooks/telemetry_budget.py`
  reports `CostResult`-based `estimated_api_equiv_usd` alongside `reported_cost_usd`;
  `/swarm telemetry [scope_id]` and the Cockpit Seat & Protocol-Overhead HUD expose the
  breakdown.
- **Wave 29.1 — Deterministic Python baton engine and live-runner stall elimination**
  (`f5fa05e`, `c02192f`; CI run `50217501502` at `c02192f`, 8/8 green): `_runner/outer_loop.py`
  drives routine DAG transitions builder → downstream, verifier dispatch, verifier PASS
  integrate/close/resume-Primary and verifier FAIL direct builder retry with zero intermediate
  `@coordinator` LLM turns; `_runner/wake_steer.py` adds the event-driven resumption retry
  queue (`0.5s/2s/5s/15s/30s` + re-attach flush); `_runner/child_turn.py` fixes persistent-resume
  route re-resolution; `_tools/submit.py` resolves the full alias chain and active lease for
  `stale_owner`; `_watchdog/nudges.py`/`service.py` bound vision/aux timeouts and warn once on
  an auto-gateway `--idle-exit` launch.
- **Wave 29.2 — Silent Craftsman workers** (`241a369`, `20c7b1d`, `d26b109`, `28b3d69`,
  `6369f9c`; CI run `50241494262` at `6369f9c`, 8/8 green): leaf builders get push-only
  context and schemas (no `hive_inbox`/`hive_task` polling), one-shot `hive_submit` with
  auto-inferred `files`, checklist flip and in-submit evidence/oracle execution, and implicit
  turn-end auto-harvest; integration fixes bind headless submit to the step project root,
  preserve checklist-gate precedence and recognized-runner auto-flip.
- **Wave 29.3 — Primary-led cognitive topology dispatch, verbatim source pinning and
  promotion safety net** (`379102f`, merge `c633f95`, `ca1afed`, `68b8cb3`; CI run
  `50269433147` at `68b8cb3`, 8/8 green): `/swarm <goal>` hands the goal plus a `<20 ms`
  zero-LLM workspace-fact snapshot to `Primary` instead of a Python heuristic router;
  `hive_scope(action='launch')` accepts `needs_coordinator`, `topology`, `pin_sources` and
  `steps`; pinned sources mount verbatim in Radix Stratum 1; structural blockers
  promote/replan mid-flight; the `swarm` skill carries the decision rubric and stays within
  the progressive-disclosure budget.
- **Wave 29.4 — Source-obligation adversarial verifier and cohesion finisher** (`debf66c`,
  merge `a3838f3`, `49f9c48`; CI run `50275786784` at `49f9c48`, 8/8 green):
  `_oracles/obligation_auditor.py` and `_bus/verification.py` falsify explicit source
  edge-clauses (ordering, pragmas, escaping, concurrency, `SIGTERM`, prose math) as a close
  blocker; `@verifier` receives a compact falsification matrix and multi-builder cohesion
  checklist while holding the ≥90% cross-agent radix shared-prefix budget.
- **Wave 29.5 — Deferred `v0.28` live hook wiring, documentation and marketplace row 30**
  (`6410dee`, merge `07fb5b6`, `fd78f1f`, `3bd1258`; CI run `50286930485` at `3bd1258`, 8/8
  green): `_hooks/live_wiring.py` fires launch `preflight_spend_shield` plus proportional
  spawn/token envelopes, close-time `repo_janitor`, `.swarm/wiki/` updates, TDD tamper check,
  SSH devbox report and async post-close `@steward` dispatch; the dashboard mounts
  `POST /artifact/inline-edit` and resolves room-mode `project_root`; `ctx.register_locale`
  catalogs and cold-chat discoverability hint are wired; `docs/architecture/01–06` are
  refreshed for v29; `scripts/verify_doc_truth.py` adds wave-status and CHANGELOG-tagging
  gates; the marketplace checklist closes row 30 at **35/36 PASS**.
- **Wave 29.6 — Anti-overfitting four-archetype generalization benchmark and `0.29.0`
  release — benchmark WAIVED (not passed):** protocol pre-registered in
  [`docs/v29/GENERALIZATION-BENCHMARK-PROTOCOL.md`](docs/v29/GENERALIZATION-BENCHMARK-PROTOCOL.md)
  (`dab682c`, merged `e0b8a36`); all five instruments are frozen and validated in Appendix A
  (`LedgerLoop-123` 123/123 ×2 stub 2/123; held-out `SPECPIPE-HO` 92/92 ×2 stub 1/92;
  `DOSSIER20-HO` 90/90 ×2 stub 5/90 mutant 84/90; `FUZZYAPP` 59/59 ×2 stub 6/59 mutant 52/59;
  `STATEOPT` 91/91 ×2 seed 39/91 mutant 78/91) and a clearly labelled harness deviation note is
  recorded. Executed benchmark attempts (early contaminated/parallel-lab-failed runs and stopped
  corrected reruns) produced **no valid complete Arm A / Arm B pair**; no judge was engaged and
  **H1–H4 are not confirmed**. All attempts, invalidity reasons, harness/validator bugs and
  limits are in [`docs/v29/GENERALIZATION-BENCHMARK-RESULTS.md`](docs/v29/GENERALIZATION-BENCHMARK-RESULTS.md);
  the plan's sign-off item 7 is explicitly waived. The `0.29.0` release commits the version
  lockstep, annotated tag `v0.29.0`, published GitHub Release and (at R2) the catalog draft
  pinned to R1's 40-hex release SHA. **This entry claims no benchmark pass, win, parity or
  loss.** Marketplace checklist remains **35/36 PASS** (row 33 catalog submission open).

## [0.28.0] — All-worlds orchestration engine: v28 Waves 28.0–28.23

**Release date:** 2026-12-17. **Status:** released — annotated tag `v0.28.0` (tag object
`0bd773b7…`) peeled to release commit R1 `405e468` on `v28-master`; GitHub Release `v0.28.0`
published non-draft; the tagged tree is CI-green on 8/8 jobs (run `50055656162`). R2 (`c9e9470`)
is the post-tag docs/catalog-SHA/tagged-receipt commit. SwarmBench v28 at the tag is **`46/46`
PASS, 0 production gaps** (tagged receipt `docs/v28/receipts/swarmbench-v0.28.0-405e468.json`; the
pre-tag receipt `swarmbench-v28.23b-46-3a7876f.json` is retained as integration-tree evidence). The
real-model WSL live lab is **PASS** on the `ee0167b` tree (one of the four labs the plan named):
`docs/v28/live-lab-report.md` records the persistent-gateway + attached-client run (scope opened,
seat bound to scope with zero `no_scope` errors, builder and verifier steps completed, verifier
independent `PASS`, coordinator resumed after seat progress, scope closed `verified=true`,
deliverable hash-matched). R1 itself is five commits and is **not** docs-only: it includes the
explicit-only opt-in arming fix (`c4acfe0`) and narrow-header CSS fix (`91fb7f3`) in addition to
the version-string lockstep, README truth fix and `§2` inventory regeneration; the live-lab PASS
predates those two runtime/desktop changes. Catalog admission (no catalog PR; marketplace 34/36)
and the plan's twelve-item sign-off checklist remain open.

Release lockstep: `0.28.0` in `plugin.yaml`, `packages/plugin/pyproject.toml`,
`packages/desktop/.hermes-package.json`, both bundled skill frontmatters, the rebuilt
`plugin.js` (`PLUGIN_VERSION_FALLBACK`, 32 modules, `node --check OK`), and every Python
manifest-version fallback (`_policies/config.py`, `_bus/pool.py`, `_hooks/state.py`,
`_board/room_auth.py`). The catalog draft `docs/v28/plugin-catalog-entry.yaml` is pinned to
`version: "0.28.0"` and `sha: "405e468cd3509f5258143f0c9029425f37a91de8"` (R1); no catalog PR has
been opened and there is no marketplace listing yet.
Persistence is unchanged from the v28 base: `SCHEMA_VERSION = 12`, `LINEAGE_SCHEMA_VERSION = 2`,
Board API `"v": 3`, `25` tables in `ALL_TABLES`; exactly `9` `hive_*` tools, `29` hooks, `6`
commands, `2` skills, `1` middleware. All changes stay plugin-only; `hermes-agent` core is
untouched and nothing imports `antigravity-hermes-bridge`.

- **Wave 28.0 — `v27.0.0` residual closure, harness and CI truth gates** (`d46ab78`, CI run
  `49234907483`): live `MOD-05` `child_turn` caller, `FRIC-03/04/05/07`, `TOOL-06` dev-server
  daemon reaping on leased ports, `OBS-09` metric write sites, Python 3.11–3.14 zero-deselect
  suite and CI truth gates.
- **Wave 28.1 — Plugin SDK seam and manifest v2** (`ba49c35`): `hermes_yaml`,
  `open_persistence_reader`, `ctx.register_session_env`, `resolve_agent_cwd`, `conversation_id`
  bindings, the runner moved off host internals, and no core/`Popen` monkeypatching.
- **Wave 28.2 — Lean companion ecosystem bridges** (`9951340`): quota/budget reserve cache with
  paused-timer wake, optional `advanced-delegation` reuse, `ctx.llm` micro-calls, optional
  worktree-clamped ACP workers, and a `15%` `@verifier` budget reserve.
- **Wave 28.3 — `.swarm/` project architecture and Topic Spaces** (`794c6cd`): three-layer
  `Global → Project → Run` config cascade with hot reload, folderless Topic Spaces, and Ghost
  Mode leaving zero files in `project_root`.
- **Wave 28.4 — Three-tier file-backed cognitive brain** (`3c75d89`, CI run `49422655154`):
  single-writer `NORTH_STAR.md` / `PLAN.json`+`FOCUS.md` / workstreams / leases, stateless
  helpers, and lease fold-up GC on scope close.
- **Wave 28.5 — Long-horizon focus and anti-drift** (`c4e0832`): recency-window goal recitation,
  shift handovers (`HANDOVER.md` + `ledger.json`), zero-progress spin detection, `0 = unlimited`
  thresholds.
- **Wave 28.6 — Pyramid default, room opt-in and Primary concierge** (`f892e7d`): interaction
  modes, `/swarm help`/`suggest`/`init`/`dry-run` via `ctx.ask_choice`, and
  `hive_scope(action='capabilities')`.
- **Wave 28.7 — Board 2.0** (`72c2732`): inter-agent `@mention` bus, zero-wake `cc:`, mid-turn
  `discovery_alert` steering, side huddles, scoped channels, reactions and live delivery state;
  additive schema v10.
- **Wave 28.8 — Orchestration 2.0** (`c8314b3` / `95069cb`): coupling-aware scaling, first-class
  workstreams, shared Turn-0 context pack, bounty board, `@chore` pit crew and partial harvest;
  additive schema v11.
- **Wave 28.9 — Twelve canonical topologies** (`482bd08`, `0dd0fb6`): one graph runtime with
  `CriticalSteps` and `parallel_speedup_factor` telemetry, `/swarm --mode` selection and desktop
  overview chrome.
- **Wave 28.10 — Dynamic role casting and workflow runner** (`7cf4a5a`): five immutable
  skeletons, `.swarm/workflows/*.yaml` runner, commit-before-read `blind_round` and protected
  minority dissent; additive `reviews` columns in schema v12.
- **Wave 28.11 — Four-posture verification and document craft** (`5930574`): postures, co-evolving
  rubrics, `anti_slop`, forensics, `prose_math`, pure-stdlib `.xlsx`/`.docx`/`.pptx` auditor and
  voice distiller registered as oracles.
- **Wave 28.12 — Software engineering and Direct-SSH devbox** (`9a1e204`): remote devbox claims
  and evidence, Red-first TDD gate, PR autopilot, IaC-to-Outbox guard, port-leased Compose
  teardown and project symbol graph.
- **Wave 28.13 — Compiled `.swarm/wiki/` and metacognitive self-healing** (`4b7999e`): locked
  seven-page wiki, `taste.md`, contradiction alerts, extract cache, mid-flight recruitment,
  orthogonal pivot and silent apprentice.
- **Wave 28.14 — Memory security (`ASI06`) and cost shield** (`dc4e8bf`): origin trust tiers and
  fencing for durable memory, `.swarmpack`/swarm-tool quarantine (`ASI04`), pre-flight cost
  shield.
- **Wave 28.15 — Anti-entropy and anti-literalism** (`03643a4`): typo canonicalizer,
  utterance-horizon guard, keyed-slot compaction, litter janitor, reversible hygiene doctor and
  ref fsck.
- **Wave 28.16 — The Steward Guild** (`b067490`): six `@warden`-governed RSI roles off the
  critical path, `<= 3%` budget share, three-run canary auto-revert and the `rsi_mutations`
  ledger (schema v12, 25 tables).
- **Wave 28.17 — SkillsBench L3 and paired eval** (`9061b65`): executable L3 skill standard,
  surgical top-2 routing, crystallizer, paired skill/mode ablation receipts and promotion gate.
- **Wave 28.18A/28.18B — AX v2, tools v2, skills v2 and middleware** (`84cc8a7`, `80fa5c3`, CI
  run `49936261340`): six seat packet composers, Active Seat Capsule across compaction, 1-turn
  compound `hive_submit`, `request_helper`, Loose-In v2 coercion, `tool_request` middleware,
  Outbox staging, terminal log distillation and namespaced read-only skills v2.
- **Wave 28.19 — Radix 3-strata prefix sharing** (`4f0f76a`, CI run `49936261340`): canonical
  schema/prefix strata with `cross_agent_prefix_share_pct` and `prefill_tokens_saved` telemetry
  and provider-gated cache-affinity hints.
- **Wave 28.20 — Zero-fatigue review UX** (`61b1ff2`, CI run `49960243374`): anti-gold-plating
  gate, attention-zone receipts, interactive diff workbench, visual outbox tray and
  `/swarm undo --external`.
- **Wave 28.21A/28.21B — Native single-user surfaces** (`3edaffc`, `3b2a185`, CI run
  `49960243374`): authenticated `GET /ui` shell, gateway cards, eight-hook Kanban sync, sandbox
  burst backends, cross-profile repo locks, `en`/`ar` RTL locales and keyboard accessibility.
- **Wave 28.22 — Marketplace compliance and catalog admission gate** (`94e9755`): manifest
  middleware declaration, `verify_doc_truth`/doctor/validate CI gates, clean-profile lifecycle,
  three-OS clean-install checks and the admission-shaped catalog draft.
- **Wave 28.23A/28.23B — Gallery, SwarmBench v28 and live-lab fixes** (`056573b`, `3a7876f`,
  `52fc09e`; live-fix1 `3c918e7`, live-fix2 `57eceb6`): twelve editable starter `.swarmpack`
  packs, all 46 SwarmBench scenarios registered and green (`46/46`, 0 production gaps), seat
  session-to-scope binding, coordinator resumption on seat progress, advisory gateway active-work
  lease, config-path adapter and live history counts; the real-model WSL live lab PASSed on
    `ee0167b`, and R1 added the explicit-only opt-in arming policy (`c4acfe0`) plus narrow-header
    CSS (`91fb7f3`). Release tagging (`v0.28.0` → R1 `405e468`, GitHub Release published) and the
    live-lab rerun are done; catalog admission and the plan's sign-off checklist remain open (one of
    four planned live labs ran; marketplace 34/36).

## [27.0.0] — Engine perfection: ground-truth verification, agent experience, lifecycle integrity and a fifteen-row SwarmBench

**Release date:** 2026-12-14. **Status:** released as the annotated tag `v27.0.0` (tag object
`08c9372b6972e7335b9dcf72afcb717d0ccdbb9d`) on commit `5aad76d`, pushed to `origin` and read back as
`08c9372` → `5aad76d`. The tagged tree is CI run **49189565557**, green on all six jobs (Windows,
macOS, Linux, desktop browser, host-doctor, docs) with SwarmBench `15/15` and no production gap open.
Documentation commits follow the tag — `ec91377` (tag and tagged-run receipt), `03e994f` (desktop
counts), `b1bd28b` (completion report), then the docs corrections — so this entry describes the tree at
`b1bd28b` plus those corrections.
**No GitHub Release and no marketplace listing** — the tag is the artifact. The tag message's
"Additive persistence 9 → 10" line is stale: `SCHEMA_VERSION` stays `9` and no migration exists; see
the erratum in [`docs/v27/README.md`](docs/v27/README.md).

Release lockstep for the `v27-engine-perfection` branch, which was cut from `4d85bad` on the annotated
`v26.0.0` tag. The version is `27.0.0` in `plugin.yaml`, `packages/desktop/.hermes-package.json`, both
bundled skill frontmatters, the generated `plugin.js` (`PLUGIN_VERSION_FALLBACK`, rebuilt from 29
modules), and every Python manifest-version fallback (`_policies/config.py`, `_bus/pool.py`,
`_hooks/state.py`, `_board/room_auth.py`). All changes stay plugin-only: `hermes-agent` core is
untouched, no core patch is required, and nothing imports `antigravity-hermes-bridge`. The
persistence contract is unchanged — `SCHEMA_VERSION` stays `9`, `LINEAGE_SCHEMA_VERSION` stays `2`,
Board API stays `"v": 3`, and every v25/v26 database opens in place with no migration step.

- **Wave 1 — test foundation (`SIMP-09`, `FRIC-08`, report 4 `G4`; `conftest.py`, `_gitkit.py`,
  `_runner/worktrees_git.py`):** the suite now runs from a golden-repo template instead of a real
  checkout per test, is order-independent serially and under `pytest -n auto`, and worktree creation
  no longer probes submodules when `.gitmodules` is absent. The full run is fast enough to be the
  per-wave gate rather than a timed-out afterthought.
- **Wave 2 — ground truth and anti-gaming (`VER-01`–`VER-10`, `CTX-08/09`, `PROJ-06/08`, `MOD-10`,
  `TOPO-05`, `SILENT-03`; `_bus/verification.py`, `_bus/reviews.py`, `_runner/worktrees_git.py`,
  `_oracles/visual.py` (new)):** `verified` now means the judge inspected and executed the real
  candidate — a detached inspection worktree at the coder's unmerged commit — never the stale
  `project_root`; two lanes that pass alone but are semantically opposed are merged onto
  `swarm/<scope>/integrate` and the scope oracle runs *inside* that tree before `project_root` moves,
  with `integration_evidence` bound to the tree that was tested. Judges receive `base_sha` plus a
  bounded unified diff, review is blinded for `@security`/`@breaker`/`@critic` with strict quorum and
  veto, profile verification modes and structured retries are wired, `needs_info` answers level-3
  questions from prior context, and domain packs can execute real oracles including headless visual QA.
- **Wave 3 — agent experience (`TOOL-01`–`TOOL-10`, `TOPO-02/03/06/07/08/10`, `PROJ-02/05/07/09/10`,
  `MOD-02/04/05/06/09`, `CTX-01`–`CTX-10`, `FRIC-01`–`FRIC-10`):** a wake inbox and post-compaction
  re-arm keep a builder's paths and goal after compaction; the cold-chat path got a token diet so a
  dormant session costs almost nothing; a spawned lane inherits the `skills` baseline and both parent
  `mcp-*` servers (reported as `inherited_mcp`, never silently dropped) plus its own `SWARM_PORT`
  lease; human `steer` can no longer be buried in chatter; topologies, project shapes and workflows
  are exercised end-to-end, and the `MOD-05` overflow classifier plus packet/model resilience were
  added. Deferrals are named in the log, not hidden: the `FRIC-03/04/05/07` friction fixes and the live
  caller that would let the classifier reshape a step mid-turn.
- **Wave 4 — lifecycle, CLI parity and Cockpit (`SILENT-01`–`SILENT-09`, `LIFE2-02/03/05/07/08/09/10`,
  `UX-01`–`UX-10`, `OBS-02`–`OBS-10`, `SIMP-03/07`):** a malformed `config.yaml` is a typed
  `parse_error` with line/column instead of a silent `{}`; a fork stores the historical 40-hex commit
  and every worktree base resolves through it instead of branching from `HEAD`; same-repo dual tabs
  take an atomic `workspace_locks` row; campaigns advance rounds autonomously, always store a digest,
  honour cost/epoch caps and close the round fence by step order rather than a clock epsilon; paused
  pods are never nudged; `EVENT_HUB` keeps `scope.*`/`escalation.*`/`board.post` and emits `resync`
  under pressure; partition retention keeps a parent partition when the host store is unresolvable;
  and every Desktop action (`reply`, `approve`, `reject`, `fork`, `retire`, `/swarm-goal`) is reachable
  from the CLI/SSH path, with Arabic RTL, settings and per-tab error bounds in the cockpit.
- **Wave 5 — SwarmBench 10 → 15, receipt privacy, CI parity (`tests/swarmbench/*`, `redact.py` (new),
  `docs/v27/receipts/*`, `.github/workflows/ci.yml`):** five new end-to-end rows (11–15) prove judge
  ground truth on a detached worktree, priority steer surviving thirty `info` posts with a blinded
  critic, v1-sequence fork plus repo lock and a two-round campaign, skills/MCP inheritance with an
  honest `worktree_commit_failed`, and CLI-only steering/approval/`needs_you` clearing with no desktop
  module loaded. Receipts and records are redacted at serialisation (`<home>`/`<tmp>`/`<user>`, evidence
  tails verbatim), so an archived receipt names no contributor and reproduces byte-identically on any
  host. CI gained `scripts/check_tool_namespaces.py` on the matrix, a `desktop-browser` job that mounts
  the real bundle in headless Chromium, `v27-*` branch triggers, and a host-doctor receipt that records
  the real `hermes` version instead of `CLI missing`.
- **Verification:** six CI jobs green on the tagged tree (`49189565557` — Windows, macOS, Linux,
  desktop browser, host-doctor, docs); SwarmBench `15/15`
  with `production_gaps_open: 0`; desktop bundle rebuilt (`v27.0.0`, 29 modules, `node --check OK`),
  SSR surface and headless browser checks pass; `install.py --dry-run/--verify` pass in a throwaway
  `HERMES_HOME`. Per-run suite counts and run ids live in `docs/SUPPORT-MATRIX.md`; per-wave commands
  and outputs live in `docs/v27/IMPLEMENTATION-LOG.md`, and the tagged-run receipts in
  `docs/v27/receipts/`.

## [26.0.0] — Autonomic swarm: elastic auto-sizing, failure reshaping, reversible landing and the SwarmBench suite

**Release date:** 2026-12-13. **Status:** released as the annotated tag
[`v26.0.0`](https://github.com/MAHDI-AQ/hermes-swarm/tree/v26.0.0) on the release commit; that tagged
tree is CI-green on all five jobs, SwarmBench is `15/15` and no production gap is open. **No GitHub
Release and no marketplace listing** — the tag is the artifact.

Release lockstep for the `v25.1-invisible-plumbing` branch. The version is `26.0.0` in
`plugin.yaml`, `packages/desktop/.hermes-package.json`, both bundled skill frontmatters, the
generated `plugin.js` (`PLUGIN_VERSION_FALLBACK`), and every Python manifest-version fallback
(`_policies/config.py`, `_bus/pool.py`, `_hooks/state.py`, `_board/room_auth.py`). All changes stay
plugin-only; `hermes-agent` core is untouched and no core patch is required.

- **Elastic auto-sizing (`_bus/profiles.py`, `_tools/scope.py`, `commands.py`, `packages/desktop/`):** an unset or `auto` profile is picked by a deterministic turn-0 blast-radius estimator (`P3` pocket, `P5`/`P7` multi-file, `P9`/`P12` multi-surface); `hive_scope(action='launch', auto_team=True)` fuses open, preflight, plan and turn 1 into one call; `@coordinator` promotes or retrenches mid-run against ready-step fanout, and panel density follows `profile.ui.surface`.
- **Autonomic failure reshaping (`_bus/steps_dag.py`, `_runner/outer_loop.py`):** attempt 1 failures on `timeout`/`context_length_exceeded`/`loop_entropy` split into file-scoped sub-steps instead of a blind retry; merge conflicts auto-create a seeded `@refinery` step with a chained independent `@verifier` before close; a bounded headless Primary turn answers level-3 questions from prior context, and only genuine ambiguity mints `needs_you`.
- **Reversibility and partial harvest (`_tools/scope_lifecycle.py`, `commands.py`, `playbooks.py`):** every close emits a `completion_receipt`; `hive_scope(action='undo')` / `/swarm undo` reverts `project_root` to `git_base_sha` while preserving `swarm/<scope>/integrate`; `harvest_partial` lands only verified workstreams; `/swarm export` writes a secret-redacted single-file proof capsule, and verified toolchain facts feed `playbooks.db`.
- **SwarmBench (`packages/plugin/tests/swarmbench/`, `docs/SWARMBENCH.md`):** ten scripted end-to-end scenarios over a loopback-only deterministic mock model, plus five suite checks — `15/15` green — asserting the four programme metrics per row with no network, API key or real subagent.
- **Verification:** the tagged tree is green on all five CI jobs (Windows, macOS, Linux, host-doctor, docs); SwarmBench `15/15`; no open production gaps. The desktop bundle rebuild reports `v26.0.0`, 25 modules, `node --check OK`. The version lockstep itself changes no runtime behaviour. Per-run suite counts and run ids live in `docs/SUPPORT-MATRIX.md`.

### [25.2] — Lifecycle resilience: cross-session catalog, close capsules, privacy retention and host resilience (rolled into 26.0.0; no separate tag)

Untagged wave cut from `v25.1-invisible-plumbing` and shipped inside `v26.0.0`.

- **Cross-session catalog and archive (`_bus/lineage.py`, `_bus/archive.py`, `dashboard/routes_read.py`):** closed swarms are readable from a fresh session — cost, verdicts and summary capsules survive the parent session's deletion — and a same-repo second session collides with the open one through `workspace_locks` and a typed choice instead of a silent second landing.
- **Close capsules, retention and privacy (`_tools/scope_lifecycle.py`, `_watchdog/retention.py`, `_bus/dual_store.py`):** every close emits a completion capsule, dual-database lifecycle sync keeps the host session store and the bus from drifting apart, and a privacy tombstone plus retention sweep purges a deleted session's swarm partition and blobs completely.
- **Host resilience (`_runner/outer_loop.py`, `_hooks/pre_llm_call.py`, `_bus/capacity.py`):** a provider `429`/`ConnectionRefused`, a laptop sleep gap or an unrecognised MCP tool degrades into a resumable wait rather than burned attempts or false stall kills; non-git folders run on a shadow git.

### [25.1] — Invisible plumbing: path virtualization, claim waits, auto-oracles and human co-editing (rolled into 26.0.0; no separate tag)

Untagged wave cut from `v25.1-invisible-plumbing` and shipped inside `v26.0.0`.

- **Path virtualization (`_guard/paths.py`, `_runner/worktree.py`):** agents address files through a stable virtual root, so a worktree path guess is transparently rewritten instead of burning the turn on a failed write.
- **Claim waits and implicit human claims (`_bus/claims.py`, `_hooks/pre_tool.py`):** a blocked claim waits on an event instead of polling, and files a human edits mid-run are classified `human:external` and merged around rather than escaping the latch.
- **Auto-oracles and in-submit verification (`_runner/oracles.py`, `_tools/submit.py`):** built-in HTML/JS and doc oracles run inside `hive_submit`, so a worker gets its verification result in the same turn it submits.
- **Human co-editing (`packages/desktop/src/*`, `_hub/live_stream.py`):** mid-run human edits and dropped files appear live on the board without tripping a conflict.

## [25.0.0] — Production-readiness gate: plugin-only Primary, facade splits, hardened OS/Git/security surfaces & the 101-question audit

**Release date:** 2026-12-12.

Release lockstep for the `v25-production-readiness` branch. The version is `25.0.0` in
`plugin.yaml`, `packages/desktop/.hermes-package.json`, both bundled skill frontmatters, the
generated `plugin.js` (`PLUGIN_VERSION_FALLBACK`), and every Python manifest-version fallback
(`_policies/config.py`, `_bus/pool.py`, `_hooks/state.py`, `_board/room_auth.py`). All changes stay
plugin-only; `hermes-agent` core is untouched and no core patch is required.

- **V25.1 plugin-only Primary (`__init__.py`, `_hooks/`):** tool registration feature-detects `defer=` on the host `PluginContext.register_tool` and records the answer (`_set_host_tool_defer_support`), so `hive_*` is direct where the host supports it and one `tool_call` hop where it defers; `_supported_kwargs` trims prompt-section and command kwargs so an older host loses a feature instead of aborting plugin load, and each section/command registers inside its own guard.
- **V25.2 separation of concerns (no behaviour change):** `watchdog.py` (1,806 L) is now a facade over `_watchdog/` (`state`, `discovery`, `sweep`, `nudges`, `retention`, `service`); `event_hub.py` over `_hub/` (`core`, `live_stream`, `sidecar`, `telemetry`); `policies.py` over `_policies/` (`profiles`, `aliases`, `config`, `capability`). Public names and monkeypatch propagation are preserved; Board API, schema and wire payloads are unchanged.
- **Capacity and residency (`_bus/capacity.py` 2,814 L, `_bus/profiles.py`, `plugin.yaml`):** admission works from the host-reported profile (`active_sessions`, `decode_slots`, `context_limit`, `tps_class`, `max_parked`, `restore_latency_s`) and holds no built-in capacity numbers; admission is context-aware and queues rather than truncating, slot classes reserve control/verifier/lead capacity, a wait-for graph refuses deadlock cycles, and the new `profile` config key carries P3–P128 presets as a shape, never a role cap.
- **Storage integrity (`_bus/audit_anchor.py`, `_bus/replay.py`, `_hub/sidecar.py`, `_bus/claims.py`):** a persisted audit-chain head/count makes truncate-then-append fail verification instead of passing, `live_state.json` is room-scoped with pid/root fencing and sharded writes, and claims carry an ABA fence with APFS case-folding keys.
- **Security (`_guard/shell_lex.py`, `_hooks/pre_tool.py`, `_guard/paths.py`, `_guard/storage_paths.py`):** fail-closed opaque-shell policy that recurses through inline wrappers, command substitution, `cmd` separators and stdin forms; gated `git` wrapper pipelines; storage-path guards that keep writes inside the swarm scratch root.
- **Git and worktrees (`_bus/claims.py`, `_bus/governance.py`, `_runner/`):** a worktree lane cannot commit or check out into `project_root`, lane commits cannot pass `--no-verify`, a stale `.git/index.lock` is repaired instead of wedging integration, stale swap trees are reaped, and a verified close no longer reports `ok:true` when nothing landed.
- **OS and process discovery (`_runner/proc_tree.py`, `_watchdog/sweep.py`, `_runner/outer_loop.py`):** portable process-tree walk, POSIX zombie handling, a `killpg` guard against signalling the host group, macOS `ps`-based lane sweep, and a macOS TCC probe that reports what it could not measure instead of implying it ran.
- **API and cockpit (`dashboard/plugin_api.py`, `_board/*`, `packages/desktop/src/*`):** typed error envelopes carrying `error_code` with real statuses (405 with `Allow`, typed 404, `400` for bad arguments), WS sockets that reject `Origin: null` and foreign sessions without host attestation, rate buckets keyed by peer rather than the claimed viewer, `429` on mutations, and the capacity strip plus windowed member grid in the cockpit (`07d-capacity-strip.js`).
- **Commands (`commands.py`, `__init__.py`):** `/swarm <goal>` plus `/swarm status | pause | resume | stop | help` with alias normalisation, and the long spellings (`swarm-status`, `swarm-goal`, `swarm-pause`, `swarm-resume`, `swarm-replay`) kept as advanced aliases with accurate descriptions.
- **Operations (`scripts/install.py`, `uninstall.py`, `rollback.py`, `support_bundle.py`, `_prereq.py`, `audit_score.py`):** install-matrix coverage for fresh, upgrade, locked-file, read-only, Unicode-path and offline hosts; `rollback.py` with a two-version drill and a schema-mismatch refusal; a redacted support bundle; and the score gate that refuses an open P0/P1 or a coverage gap and applies only signed P1 exceptions.
- **Audit (`docs/v25/`):** 101 questions over 13 final packages score `passed=99 unresolved=2 blockers=0 accepted_exceptions=1` (exit `0`). `OS-02` (P1, macOS TCC-protected paths) is an accepted exception signed by the repository owner and expiring `2027-03-12`; `ARCH-08` (P2) is the one non-blocking FAIL. A signed exception is not a measurement: OS-02 stays `UNVERIFIED` in `docs/v25/audit-ledger.md`.
- **Verification (local Windows run, not CI):** full suite in two segments — `1112` collected, `1088 passed, 7 failed, 13 skipped` (`2` deselected). The failing set is ordering-sensitive: a second pass failed `6` of the same cluster, every one of those tests passes when run individually, and the same lockstep cluster fails on the pre-bump `750ef29` tree in this environment. The 2 deselected tests are `test_v25_api_residuals.py` SSE-viewer cases that hang on `/events` at `750ef29` as well. `test_versions.py`, `test_schemas_namespaces_v7.py` and the v13 lockstep/namespace test: `11 passed`; `check_tool_namespaces.py` → `0` collisions (9 + 7 tools). `build.mjs` → `v25.0.0`, 23 modules, 23,748 L, `node --check OK`; `surface.test.mjs` → `121` checks passed. `audit_score.py` over the 13 final packages → `PASS (1 accepted P1 exception)`, exit `0`.

## [24.0.0] — Production hardening overhaul: 46 verified defects, uncapped scale, facade decomposition, atomic installer & live E2E

Wave-by-wave implementation of the 2026-12-10 independent architecture consultation (`Hermes-Harness/Consultations/2026-12-10-hermes-swarm-v23-consultation-result.md`). All changes stay plugin-only; `hermes-agent` core is untouched.

- **Wave 0 — correctness, security, lifecycle & non-deferred tools (`tools.py`, `hooks.py`, `bus.py`, `loop_driver.py`, `policies.py`, `commands.py`, `plugin.yaml`):** repaired reparent/fork/epoch-cap/replay SQL, restricted Tier-3 `approval_resolve` to the root human owner, enforced single-use approvals, hardened per-segment Tier-3 matching (`# swarm/`, `localhost`, `curl -d/-F`, PowerShell `-EncodedCommand`, `execute_code` subprocess AST), fixed oracle-amendment SQL/role lists/judge scratch, tree-wide claim overlap, `roster_revive` warm revival, `step_reassign_warm` state retention, verdict `can_judge`, `post_msg` CAS spill, and deleted the `shutil.copy2` project-root clobber in favour of CAS-only handback with junction unlink, per-repo merge lock, checked `git commit`, and archive-safe landing. Teammates now receive permitted `hive_*` tools directly with a frozen tool snapshot (`defer="never"` where the host supports it).
- **Wave 1 — scale engine & cold-session cost (`bus.py`, `store_schema.py`, `watchdog.py`, `runtime_state.py`, `hooks.py`, `intent_guard.py`, `loop_driver.py`):** `WeakKeyDictionary` connection locks, once-per-inode schema cache, `scope_counters` O(1) board sequence, durable `runtime_kv` (AIMD/bounces/pending wakes), hourly `retention_pass` + passive WAL checkpoints, RAM budget cache with a 1 s coalesced flusher, event-driven `hive_wake(wait)`, cross-OS shell tokenizer, and JS/heredoc mutation detection. The multi-thread clock-skew stall in `watchdog.py` and the missing `os.getcwd()` fallback in `hive_scope(integrate)` were caught and fixed during integration.
- **Wave 2 — schema/transport (`schemas.py`, `tools.py`, `board_state.py`, `dashboard/plugin_api.py`, `event_hub.py`):** complete Loose-In schemas (≤4,600 tokens) with handler-parity lint, auto-compact read defaults, `@parent`/tree artifact reads, per-table watermark slice cache, O(1) incremental `audit_verify`, fine-grained WS slices, unified telemetry, correct `/flamegraph` topo/`span.*`/tip-session handling, thinned SSE, and a cross-process `live_state.json` sidecar.
- **Wave 3 — facade-preserving decomposition:** `bus`/`tools`/`hooks`/`intent_guard`/`runtime_state`/`loop_driver`/`board_state`/`dashboard/plugin_api` are now 20–155 L facades over cohesive `_bus`/`_tools`/`_hooks`/`_guard`/`_runner`/`_board`/`dashboard` submodules with monkeypatch-propagating facades and a `RuntimeState` singleton. Largest module fell from 9,103 L to 1,816 L; measured raw Python LOC rose +10,267 L (facade/scaffolding cost) — documented honestly in `docs/ARCHITECTURE.md §2.1`.
- **Wave 4 — desktop & RTL (`packages/desktop/*`):** zero-dep `build.mjs` with version injection and duplicate-symbol checks, mascot/tab splits (22 modules), 65 RTL logical-CSS conversions, Arabic `dir="rtl"` Playwright pass over all five tabs at 340/760/1200 px, and a real live `uvicorn` + compiled `plugin.js` E2E (`live_gateway_e2e.py` + `live_e2e.mjs`). The E2E caught and this release fixes `/flamegraph?scope_id=all` returning 404.
- **Wave 5 — atomic installer & docs (`scripts/install.py`, `scripts/uninstall.py`, `docs/*`):** stage-and-swap with lock-safe `os.replace`, `EXIT_PARTIAL_LOCKED = 3` without pre-deleting unlocked files, SHA-256 `.install-manifest.json`, repo↔install parity `--verify`, `allow_gateway_injection` config parity, comment-preserving YAML edits, read-only-safe uninstall, and the v24 facade map/architecture docs. New `test_v24_wave5_installer.py` covers fresh install, single-byte drift, simulated Windows locks, and uninstall.
- **Verification:** `315 passed, 2 skipped, 0 failed` (`317` collected); Desktop `23,067` L / `22` modules, `node --check OK`, `surface.test.mjs` all green; EN+AR Chromium passes with zero overflow/console/page errors; live gateway E2E passes; `0` tool-namespace collisions.

## [23.0.0] — Production hardening, uncapped scale, cold-session isolation & modularization

- **Cold-session isolation & O(1) short-circuit (`runtime_state.py`, `intent_guard.py`, `hooks.py`):** Removed global blocks on `$HERMES_HOME`, `cache`, `cache/scratch`, and unrelated `plugin-data` roots; moved swarm scratch under `<bus_root>/sessions/<owner>/scratch/`; short-circuited non-swarm sessions in O(1) RAM; folded redundant middlewares into lifecycle hooks.
- **Security & opt-in fixes (`hooks.py`, `intent_guard.py`, `policies.py`):** Fixed `B1-SEC` batched role-as-tool early-return bypass; fixed `A2-REG` plain-text opt-in arming (`_is_user_armed`); hardened `_is_measurement_shell` / `_inspect_execute_code_detail` (`E4/G1-BYP`); eliminated judge `record_globs` write leakage (`B3`); replaced `C4-REG` prose/retry bypass with SQLite state + per-`(turn, attempt)` nudges; unified Primary post-close unlock + `hive_scope(suspend | resume)`.
- **Schema v8, DAG/claims/worktree hardening & uncapped scale (`store_schema.py`, `bus.py`, `loop_driver.py`, `tools.py`):** Bumped to `SCHEMA_VERSION = 8` (`claim_history`, `worktrees`, `boot_epoch_id`, `orphaned`, `wave_num`); fixed `C1`/`C2`/`C3`/`C5`/`B4`/`B5`/`D2`/`E1–E3` & `hive_artifact(name=...)`; wired `0 = unlimited` across worker/tree/depth/wake/bounce caps with cycle detection, FIFO queueing, AIMD `429` backoff, and progress-aware loop breaking; switched worktree handback to `git status`/`git diff` across all outcomes and preserved `.venv`/`node_modules` read-only junctions.
- **Board API v3, Desktop Cockpit & Installer (`board_state.py`, `plugin_api.py`, `packages/desktop/src/*`, `scripts/install.py`, `scripts/uninstall.py`):** Replaced `?` `needs_you` heuristic with unresolved human `need_decision` queries; made `/events` SSE event-driven; modularized `plugin.js` via `build.mjs`; removed `/swarm stop` rewrite; fixed `stream.close()` & non-HTTP SSE fallback; uncapped `$liveStreams`; fixed `install.py` minimal `config.yaml` handling, `--verify`, all `skills/*` installs, and added `scripts/uninstall.py`.

## [22.0.0] — Entry truth, advisory discovery, spawn repair & coordinator record rights

Wave 1 of the v22 hardening pass against `docs/v22-defect-ledger.md` (defects A1–A3, B1–B2 of the
2026-12-10 sprint report). Staged on `v22-hardening`; not installed.

- **`/swarm <goal>` exists (`__init__.py`, `plugin.yaml`).** Registered the command the skills and
  help text already advertised, routing through `_launch_swarm`; `/swarm off` disarms the session.
  Previously the CLI refused `/swarm` before the model saw it while `_SKILL_SWARM_INVOKED_RE` matched
  a trigger nothing delivered.
- **Reading the `swarm` skill no longer arms a swarm (`__init__.py`).** Discovery is now advisory:
  `_is_user_armed()` gates the Vision-Only Primary guard on an explicit user arm (slash command or
  opt-in request) instead of on a successful `skill_view`. A discovery read queues a one-line
  "loaded, not armed" hint; an explicit opt-out drops any queued hint. Behaviour change: a session
  that only read the skill keeps its full toolset.
- **Opt-in detection extended and announced (`__init__.py`).** `_OPT_IN_LAUNCH_RE` accepts
  `<hermes> swarm edition|mode`; every arm now emits `_SWARM_ARMED_HINT` so a false positive is
  visible and reversible with `/swarm off`.
- **Single-teammate spawn is repaired, not refused (`__init__.py`).** `tool_call(calls=[{name:
  'coordinator', brief: …}])` is rewritten into `hive_spawn` via `modify`; a bare role name with no
  brief still blocks. The `tool_call` transport no longer dead-ends the turn on a paperwork error.
- **Coordinator may write the swarm record (`policies.py`).** `_COORDINATOR_COORD_GLOBS` now includes
  `Evidence/`, `Handoffs/`, `Authority/`, `Execution/`, `Plans/` and `claims/`, so the coordinator can
  keep claim records, wave notes and evidence while project source stays read-only.
- **Measurement is not building (`__init__.py`).** `execute_code` is now judged by what it does: a
  read-only measurement script (hash, line count) is allowed even for an armed Primary, and a detected
  mutation still blocks. Plain inspection commands (`sha256sum`, `wc`, `git diff`, …) pass a narrow
  allowlist before the QA/shell classifier, so "inspect the proof" no longer fails as "self-verify".
- **Every writable lane keeps the record (`policies.py`, `plugin.yaml`).** Lanes get the record globs in
  addition to their assigned paths, so a coder can always write its own claim and evidence note. The new
  `record_globs` setting overrides the shipped folder names for installers with other conventions.
- **Wake hygiene and honest retries (`__init__.py`, `loop_driver.py`).** A lane that parks or reports a
  blocker is no longer forced into a partial submit, `pre_verify` nudges at most once per turn, and a
  retry consumes an attempt only for a real failure (clamped at `max_attempts`).
- **Claims are visible (`tools.py`).** `hive_scope(action="status")` lists claim rows even when the lease
  has expired (`live: false`) instead of reporting an empty list while claims exist.
- **Owner precedence (`__init__.py`).** The Primary prompt's authority order now starts at the user's
  newest instruction; a stale sentence in a prompt, memory, skill or tool description can no longer
  outrank what the owner just asked for.

## [21.0.0] - 2026-12-09 — Worktree CWD-Safe Shell, Venv Read-Only QA, Auto-Handback, 3-Tier QA & Zero-Turn Integration

- **CWD-Safe Worktree Shell & Project-Venv Read-Only QA (`__init__.py`, `policies.py`).** Allowed worktree-isolated writers running inside their own `worktree_path` (`eff_cwd`/`base_cwd` in `allowed_wt_dirs`) to execute empty-target commands (`pytest`, `python3 -c`, `node`, `git add`/`git commit` on `swarm/<scope>/<lane>`) without false `could not verify target path` blocks, while keeping `project_root` commits/writes, escapes, and Tier-3 `git push` strictly blocked/gated. Added `allow_venv_readonly_exec=True` on `verifier`/`critic`/`auditor` (`policies.py`) and stripped `.exe`/`.cmd`/`.bat` suffixes in `_entry_is_scratch_confined` so `.venv/Scripts/python.exe -m pytest -o cache_dir=<own_scratch>` is permitted while `pip install` and foreign `cache_dir` remain blocked.
- **Zero-Turn `hive_scope(action="integrate")`, Auto-Handback of Gitignored Artifacts & Non-Code Parity (`schemas.py`, `tools.py`, `loop_driver.py`, `bus.py`).** Added `hive_scope(action="integrate")` + `integrate_scope_worktrees` draining clean `merge_queue` rows onto `swarm/<scope_id>/integrate` with zero coordinator turns (auto-draining on `close`), `collect_worktree_handback_files` mirroring newly created/modified worktree outputs (including gitignored `*.png`/`*.log`/reports) to CAS and `project_root`, fixed `_infer_domain_profile` so SWE/simulator prompts classify as `software` instead of `ops`, added `campaign_pending_summary` + `backlog_item_id` linking, expanded non-code `hive_submit` evidence (`wc`, `jq`, `csv*`, `linkcheck`, `npx playwright`, `attachments`) for `briefer`/`synthesizer`/`documenter`/`researcher`/`auditor`, and upgraded `compile_work_packet` with 3-Tier QA and `edges_json` guidance.
- **Progressive-Disclosure Playbooks & Desktop Lockstep (`skills/swarm/references/*.md`, `packages/desktop/`).** Updated `qa-and-verification.md` (3-Tier Verification Protocol, `.venv` scratch cache flags, Fast-Lane Research QA), `topologies.md` (`edges_json` QA->Fix cycles + `hive_scope(action="integrate")`), `campaigns-and-epochs.md` (`campaign_next_epoch` & `backlog_items` progression), and `worktrees-and-oracles.md` (auto-commit + auto-handback), and bumped version lockstep to `21.0.0`.

## [20.0.0] - 2026-12-09 — Research-Lab Mission Control ADE, Time-Travel Replay & Fork, Flamegraph, Pod Steering, Artifact Studio & Opt-In Playbooks

- **Time-Travel Replay & Counterfactual Fork, Pod Pause, Contract-Net Affinity & Opt-In Isolated `playbooks.db` (`store_schema.py`, `bus.py`, `playbooks.py`).** Added `scopes.paused_pods_json` via `ensure_v20_schema`, `pod_set_paused`/`pod_list_paused`/`pod_is_paused`, `replay_state_at_seq(conn, scope_id, at_seq)`, `fork_scope_from_seq(conn, source_scope_id, at_seq, override_goal, steer_note)`, and `score_warm_affinity`. Created `playbooks.py` backed by isolated `<HERMES_HOME>/plugin-data/swarm-bus/playbooks.db` (never touching `MEMORY.md`/`USER.md`) with `sanitize_playbook_guidance` anti-poisoning checks, `record_candidate_rule` (`quarantined`), `promote_eligible_rules` (`success_runs >= 2`), `select_active_rules` (`<= 3`, `<= 120` tokens), `record_rule_outcome` (auto-demote at `regressions >= 2`), and `playbook_stats`.
- **Counterfactual `hive_scope(action="fork")`, Warm Affinity Claiming, Dynamic Topology Morphing & Opt-In Playbook Injection (`schemas.py`, `tools.py`, `loop_driver.py`).** Added `fork` (`from_seq`, `steer_note`) to `HIVE_SCOPE` and `tools.hive_scope`, wired `pod_is_paused` into `spawn_step`, wired `score_warm_affinity` into `hive_task(action="claim")`, added `should_morph_step_to_subgraph` emitting `topology.morph_recommended` on `>= 2` verification failures or `>= 70%` budget, and gated `playbooks.select_active_rules` / `record_candidate_rule` strictly behind `playbooks_opt_in=True`.
- **18-Key Settings, `playbooks.db` Protection, `/swarm-replay` & Playbook (`__init__.py`, `plugin.yaml`, `skills/swarm/`).** Added `playbooks_opt_in`, `enable_flamegraph_spans`, and `dynamic_topology_morph` (`18` `config_schema` keys) reflected live by `get_runtime_config(refresh=True)`; blocked direct agent reads/writes/SQLite probes to `playbooks.db`; registered `/swarm-replay`; and added `skills/swarm/references/ade-mission-control.md`.
- **Replay/Fork/Flamegraph Routes, Pod Steering & Frontier Desktop Studio (`board_state.py`, `dashboard/plugin_api.py`, `packages/desktop/plugin.js`, `packages/desktop/.hermes-package.json`).** Exposed `paused_pods[]` and `playbook_stats` in `state_payload` / WS patches (`< 70 KB` overview); added `GET /replay`, root-owner `POST /fork`, `GET /flamegraph` (`is_critical_path` spans), and `POST /say` (`pause_pod`/`resume_pod`/`steer_pod`); and added Time-Travel Replay Scrub Bar + `[Fork from #seq]`, Critical-Path Flamegraph tab, Pod-Level Live Steering controls, `Unified | Split` diff toggle, Before/After Swipe + Onion-Skin `MediaLightbox` compare, Rubric Scorecards, and feature-detected `registerKanbanCardBadges` / `registerSettingsPage` bridges with EN/AR i18n parity.

## [19.0.0] - 2026-12-09 — Git Worktrees, 11 DomainPacks, 4-Tier Guardrails, SHA-256 Audit Chain, Oracle Custody & Tournaments

- **Git Worktree-per-Worker Pool, `merge_queue`, 11 `DomainPack`s, SHA-256 `audit_chain` & Cross-Family Judges (`store_schema.py`, `bus.py`, `domain_packs.py`, `policies.py`).** Added `V19_TABLES` (`merge_queue`, `pending_external_actions`, `audit_chain`) and additive columns (`scopes.domain_pack`, `scopes.oracle_manifest_json`, `steps.author_model_family`). Implemented `merge_queue_enqueue`/`list`/`update`, `pending_action_enqueue`/`list`/`resolve`, tamper-evident SHA-256 `audit_append` + `audit_verify` (including external JSONL receipt verification and `>=5` blocks/60s `possible_prompt_injection` detection), and `write_epoch_receipt`. Created `domain_packs.py` with 11 built-in `DomainPack` manifests (`software`, `science.lit`, `quant.ml`, `legal.compliance`, `strategy.product`, `creative.studio`, `ops.sre`, `edu.curriculum`, `l10n.global`, `hw.engineering`, `exec.cos` + custom `packs/*.yaml` loader) and `auto_detect_domain_pack`. Added `infer_model_family` and `select_cross_family_judge_model` in `policies.py`.
- **Worktree Isolation, `race_group` Tournaments, Sycophancy & Citation Oracles (`schemas.py`, `tools.py`, `loop_driver.py`).** Added `provision_worker_worktree` (`.worktreeinclude` secret filtering + safe link hydration + non-git fallback), `enqueue_and_rebase_worktree` onto `swarm/<scope>/integrate` with semantic `refinery` conflict packets, and `cleanup_scope_worktrees`. Wired `hive_scope(audit_verify|approvals_list|approval_resolve)`, `hive_task(adopt_winner)` for `race_group` tournaments, `hive_review(ab_swap)` + cross-family judge selection, `sycophancy_guard` rejecting unverified QA `pass` verdicts with zero evidence, and `citation_oracle_failed` (`oracle_type="citations"`).
- **4-Tier Guardrails, Oracle Anti-Tamper, 15-Key Settings & Playbook (`__init__.py`, `plugin.yaml`, `skills/swarm/`).** Added `_check_tier3_gate` (interactive `swarm:tier3:<sha>` parameter-bound approvals vs overnight `pending_external_actions` Morning Approval Queue), `_oracle_tamper_reason` (blocking builder assertion weakening or skip marks in oracle-protected paths without an approved `oracle_amendment`), `_record_audit_event` SHA-256 logging, worktree write confinement, `isolation_mode`/`tier3_overnight_policy`/`oracle_anti_tamper` settings (`15` keys), and `skills/swarm/references/worktrees-and-oracles.md`.
- **Governance Telemetry, `/audit/verify` + `/approvals/resolve` & Desktop Cards (`board_state.py`, `dashboard/plugin_api.py`, `packages/desktop/plugin.js`, `packages/desktop/.hermes-package.json`).** Exposed `domain_pack`, `audit_chain_status`, `pending_approvals[]`, `merge_queue[]`, and `race_groups[]` in `state_payload` / WS patches (`< 70 KB` overview); added `GET /audit/verify` and root-owner `POST /approvals/resolve`; and added `DomainPack` adaptive vocabulary + badge, interactive `✓ Chain Verified` / `⚠ Chain Anomaly` badge, Morning Approval Queue `[Approve]`/`[Reject]` card, worktree branch pills, and Merge Queue / Tournament pills with EN/AR i18n parity.

## [18.0.0] - 2026-12-09 — Loops-Within-Loops Epoch Engine, Cyclic State Graphs, FTS5 Memory, Blast-Radius Budgets & Hermes SDK

- **Loops-Within-Loops Epoch Engine, FTS5 `hive_memory`, Cyclic Edges & 5D Budgets (`store_schema.py`, `bus.py`, `policies.py`).** Added idempotent `V18_TABLES` (`campaigns`, `epochs`, `backlog_items`, `events`), `facts_fts` (`FTS5` virtual table with `LIKE` fallback), and `ALTER TABLE` columns (`steps.edges_json`, `steps.subscribe_facts_json`, `scopes.budget_json`). Implemented `campaign_open`/`get`/`for_scope`/`list`/`update`, `epoch_start`/`close`, `backlog_add`/`list`/`update` (signature-hash deduplication and rejected tombstones), `build_epoch_capsule` (`<= 6144` bytes), `check_epoch_breakers` (`oscillation` `A->B->A`, `diminishing_returns` `< epsilon` over 3 epochs, `consecutive_failures`, `cost_cap`/`epoch_cap`/`wall_cap`), `evaluate_step_edges` (`warm_reassign`/`trigger_step`/`escalate_coordinator` with `max_loops`), `matching_fact_subscribers`, `fact_search` (`bm25` + `max_tokens` packing), `record_usage_and_check_budget` (`ok`/`warn_80`/`freeze_100`), `event_append`/`events_since`, and `MODEL_TIERS` defaults across all 25 `RoleProfile` definitions.
- **Zero-Token Cyclic Router, Heterogeneous Model Tiers & Campaign Tools (`schemas.py`, `tools.py`, `loop_driver.py`).** Extended `HIVE_SCOPE` (`campaign_open`, `campaign_status`, `campaign_next_epoch`, `campaign_pause`, `campaign_resume`, `backlog_add`, `backlog_list`), `HIVE_TASK` (`edges`, `subscribe_facts`), and `HIVE_MEMORY` (`query`, `max_tokens`) while staying within tool/token budgets (`106` params, `9` tools). Raised `hive_scope(open)` `max_members` clamp to `64`, added `_has_dag_cycle` (`error_code='dag_cycle'`) and cascading terminal failure skip, wired `on_step_completed` zero-token edge routing and `wake_fact_subscribers`, added live `model_tier_*` resolution + `429`/quota fallback in `_run_worker`, and added `generate_morning_digest` (`morning_digest.md` + `ctx.post_card`).
- **12-Key Native Settings, Hermes Middleware/Commands & Progressive Skills (`__init__.py`, `plugin.yaml`, `skills/swarm/`).** Added `max_cost_usd_default`, `default_epoch_cap`, `auto_model_routing`, and `notify_on_complete` to `plugin.yaml` `config_schema` (`12` fields) and live `get_runtime_config(refresh=True)`; registered feature-detected `llm_execution`/`tool_execution` middleware (`record_usage_and_check_budget` + `events`) and `/swarm-goal`, `/swarm-pause`, `/swarm-resume` commands; fixed `topologies.md` (`hive_task`); and added `skills/swarm/references/campaigns-and-epochs.md`.
- **Campaign Telemetry, `/brief` + `/campaign/control` & Hermes Desktop SDK (`board_state.py`, `dashboard/plugin_api.py`, `packages/desktop/plugin.js`, `packages/desktop/.hermes-package.json`).** Exposed `ui_prefs.notify_on_complete` and `campaign` summary in `state_payload` / WS patches (`< 65 KB` overview), added `GET /brief` and root-owner `POST /campaign/control` (`pause`/`resume`/`inject_backlog`), and added `CampaignTrajectoryStrip`, collapsible Morning Executive Brief card, `statusBar.right` live pill, and deduplicated `ctx.os?.notify` / `ctx.pet?.say` integrations with EN/AR i18n parity.

## [17.0.0] - 2026-12-09 — Universal Mission Control, Native Plugin Settings, 32-Agent Pods & Dual-Swarm Forensic Fixes

- **Fresh Per-Run Subagent IDs, Leaf-Only Pod Semaphore & 32-Agent Policies (`bus.py`, `policies.py`, `schemas.py`, `tools.py`, `loop_driver.py`).** Preserved `saved_sid` durable history lookup in `_run_worker` while minting fresh per-run `run_subagent_id`s so Desktop background-task and subagent bars persist across warm wakes (`attempt >= 2`, `wake >= 1`). Added `_DynamicSemaphore` (`_LEAF_CONCURRENCY_SEM`, `max_concurrent_children`) so `@coordinator` and `@lead` wakes never starve, raised `MEMBER_CAP_CEILING = 64` and Tier-C default `tree_cap = 32`, added intent-first `_infer_domain_profile`, granted `allow_scratch_write=True` and inherited `web`/`browser`/`vision` to `researcher`/`briefer`/`analyst`/`auditor`/`security`, expanded `_COORDINATOR_COORD_GLOBS` and localization (`translator`/`localizer`/`l10n`, `locales/**`, `*.po`, `*.xliff`), added `hive_scope(action='list')` -> `'status'`, accepted integer artifact IDs in `HIVE_SUBMIT.attachments` and exit-0 verification probes as post-edit evidence, and added `patch`-first, `process_manage(action='kill')`, `env_runtime` caching, and `skill_view('swarm', file_path='references/...')` brief rules.
- **Native Plugin Settings, Dual-Swarm Hook Fixes & Progressive Skills (`__init__.py`, `plugin.yaml`, `skills/swarm/`).** Added 8-key `config_schema` in `plugin.yaml` with live `get_runtime_config(refresh=True)` / `config.yaml` refresh; permitted read-only own-blob heredocs while blocking blob writes and foreign blobs; exempted `SCR=.../scratch/...` + project-local `sqlite3` from `swarm_bus.db` heuristics; resolved `eff_cwd`/safe `/tmp/` scratch paths while blocking `..` traversals; enabled scratch-confined `verifier`/`critic` Python/Node/Playwright scripts while blocking `pip install`, workspace `rm -rf`, and project-tree edits; kept `SKILL.md` (`22L`) & `swarm-cooperation/SKILL.md` (`13L`) lean; and added `skills/swarm/references/{topologies.md,domain-playbooks.md,qa-and-verification.md}`.
- **Adaptive Mission Control Cockpit & Mascot Visual Polish (`board_state.py`, `dashboard/plugin_api.py`, `packages/desktop/plugin.js`, `packages/desktop/.hermes-package.json`).** Exposed `ui_prefs` and lightweight pod grouping metadata (`parent_scope_id`, `workstream_id`, `is_lead`, `pod_label`) in `state_payload` and WS patches; scoped `$lightbox`, `$mascotInspector`, and `Ctrl/Cmd+K` strictly per pane mount; bumped card/detail/tile/matrix avatars to native `64`/`48`/`32px` `crispEdges` sizes; clamped `thinking` eye `dy` shifts in `[-0.25px, 0]` to eliminate ghost-white eyes; added `900ms` state-dwell anti-flicker with decoupled blink/breath WAAPI loops; and replaced the 1-col list with the Adaptive Mission Control Grid (`Cards` -> `Squad Tiles` -> `Workstream/@lead Pods + Pixel Matrix`) and `Auto | Cards | Matrix` density toggle.

## [16.0.0] - 2026-12-09 — North-Star ADE: Root-First Toolsets, Warm Teammates, Scratch Isolation & Board Bloat Control

- **Warm Persistent Teammates, Root-First Capabilities & Child Heartbeat Isolation (`bus.py`, `policies.py`, `schemas.py`, `tools.py`, `loop_driver.py`).** Added `STATE_DORMANT = "dormant"` on clean `scope_close` (keeping `cancelled`/`retire` as `"retired"`), `bus.scope_reopen` un-dormant restoration, `bus.step_reassign_warm` (`hive_spawn` reusing settled `done`/`dormant` `child_session` with `attempt += 1`), `WAKE_COALESCE_WINDOW_S = 3.0` wake deduplication, `bus.fact_put` case/namespace key upsert, `bus.claim_release_for_member` automatic claim release on `hive_submit(done)`, `bus.scope_active_unsubmitted_with_work` close guard (`error_code='active_unsubmitted_work'`), `bus.is_session_authorized_for_scope` canonical auth, batch `hive_scope(action='retire', targets=[...]|target='all_settled')`, coalesced multi-target `hive_submit` verdict messages, and `_retired_addressee_hint` on `hive_post`. Fixed `_parent_enabled_toolsets` to resolve root/host capabilities first (preserving `vision`/`browser`/`web` for `critic`/`verifier`/`designer`/`researcher` spawned under `@coordinator`), added `blind_visual_verdict` protection against uninspected visual `PASS` verdicts, wrapped `p_agent` in `_ActivityIsolatedParentProxy` so child `_Heartbeat` ticks never mutate Primary's `ROOT_SID` activity, added `allow_scratch_write=True` on QA roles (`verifier`/`critic`/`auditor`/`breaker`), and packed a compact `hive_*` cheat-sheet, active facts, `Scratch directory`, and tree index (omitted on `is_blinded=True`) into `compile_work_packet`.
- **MSYS Own-Scratch, `<HERMES_HOME>/tools/` RO Exemption & Skill Alignment (`__init__.py`, `plugin.yaml`, `skills/*/SKILL.md`).** Added bidirectional MSYS `/x/...` <-> `X:/...` path normalization across scratch and shell guards, exempted `<HERMES_HOME>/tools/` read-only inspections while blocking mutations and `..` traversals, permitted `allow_scratch_write` QA lanes to write and publish attachments strictly inside their own `scratch_dir` without invalidating test evidence, updated worker `delegate_task` refusals to direct to `@coordinator` via `hive_post` (never `hive_spawn`), removed `deliverable_kind`/`hive_inbox(wait=...)` skill drift, and bumped all manifests/modules to `16.0.0`.
- **Board Payload Modularity, Scale Collapse & Public Marketplace Readiness (`board_state.py`, `dashboard/plugin_api.py`, `packages/desktop/plugin.js`, `LICENSE`, `README.md`, `.gitignore`, `packages/plugin/tests/`).** Added `_build_overview_claims_summary` (`<= 12` compact previews), `_trim_artifacts_for_payload` (`30`-evidence cap preserving 100% deliverables/images/notes/verdicts), `_collect_session_telemetry` + `_build_cache_efficiency_summary` (`cache_hit_pct`), `dormant` state mapping (`display_state='done'`, `triage_tier='settled'`), smart `Completed (N)` collapse in Desktop `Overview`/`Members` when total teammates `> 8`, added MIT `LICENSE`, updated `README.md` and `.gitignore`, eliminated hardcoded user paths across test files, and added `packages/plugin/tests/test_v16_north_star.py`.

## [15.0.0] - 2026-12-09 — Deferred-Schema Parity, Native Batch Spawn, Wake Tickets & True 64×64 Pixel Mascot Studio

- **Deferred-Validation Parity, Native Batch `hive_spawn` & Tool Guard Hardening (`schemas.py`, `tools.py`, `bus.py`, `__init__.py`, `scripts/install.py`).** Removed rigid `additionalProperties: false` blocks, added optional `scope_id` across `hive_*` tools, broadened `hive_memory(action=...)` enums, set `HIVE_SUBMIT.required = []` (`message`/`body` alias parity), and aligned all 11 static `hive_*` tools with Hermes `validate_deferred_call_args`. Added native `hive_spawn(workers=[...])` batch wave launch (Vision-Only Primary mixed-batch gate, topological `depends_on` ordering with explicit cycle rejection, defense-in-depth worker spawn rejection, and idempotent pre-insert dedup via `bus.find_existing_open_step_for_lane`), cross-swarm `hive_scope(open)` `scope_id_conflict` isolation, active `@coordinator`/`@lead`-only `parent_scope_id` nested sub-swarm role gate, and caller-bound root `owner_session`, honest unverified `force=True` `scope_close` (`verified=False`, `closed_by='forced'`), idempotent `hive_scope(action='open')` reuse, normalized `hive_task(action='claim')` paths with confined worker `paths` escalation blocks on `claim`/`split`, `hive_artifact` `slice` pagination hints, automatic `escalation_open` on `NEEDS_INFO` verdicts, full pre- and post-tool enforcement across repaired and batched `tool_call(calls=[...])` envelopes (`_maybe_repair_tool_call_envelope` no early-return bypass and `_iter_wrapped_tool_calls`), compound mutating shell evidence invalidation (`_shell_has_compound_mutation`), `Path.home()`/`AppData/Local/hermes/plugin-data` probe blocking, null-redirect allowance (`2>/dev/null`, `NUL`), third-party appdata allowlisting, role-aware coordinator shell guidance, pure-doc exclusion from `evidence_invalidate` with named `invalidating_file` attribution, and installer pruning of `.pytest_cache`, `tests`, and test harness artifacts (`scripts/install.py`).
- **Wake Tickets, Turn-Exit Steer Recovery & Canonical 11-State Telemetry (`loop_driver.py`, `__init__.py`, `event_hub.py`, `watchdog.py`).** Added synthetic negative steer tickets (`allocate_wake_ticket()`) so non-message wakes recover cleanly on turn-exit drain without advancing `last_wake_seq`, plus durable `pending_wake=1` persistence when `child.steer` returns `False` during exit races. Upgraded `classify_tool_activity`, `touch_live_activity` (`since_ts` preservation across matching state/tool and `0.12s` activity coalesce), post-tool `activity_kind='thinking'` transitions, `LIVE_MEMBER_STREAM.set_generating`, and parked `@coordinator` `waiting_tool` monitoring vs `standby` while keeping active tool streams from tripping `STALL_AFTER_SECONDS` false-stall warnings.
- **SQLite Mission HUD, Earned Badges, 64×64 Pixel Mascot Studio & Desktop Polish (`board_state.py`, `dashboard/plugin_api.py`, `packages/desktop/plugin.js`, `packages/desktop/.hermes-package.json`, `plugin.yaml`, `skills/`).** Added SQLite-derived `overview.mission_phase` (`launch`/`plan`/`build`/`verify`/`reopened`/`shipped`/`cancelled`, with `phase`, `current`, `verified`, and `checks_total`), honest unverified force-close suppression of `verify` / `verified_ship` / writer `deep_researcher`, proven `badges` / `swarm_badges` (zero fabricated metrics), `Files` `category='note'` / `'Report'` classification, word-boundary truncation, `sw-` scratch claim scrubbing, single-query unread counting, `_STATE_MODEL_LRU`, and `overview` inclusion in `_extract_patch_data`. Rebuilt avatars as true `64×64` `crispEdges` pixel-art workstations (`512×512` `8×` studio LOD, horizontal-run `<path>` integer pixels with zero Bezier curves, `image-rendering: pixelated`, `6` hue-shifted skin tones, `4` face/eye archetypes, `8` distinct coder personas + `26` role personas, `11` canonical states, and `3` cozy Standby vignettes `coffee`/`phone`/`music`), added parked `@coordinator` `Monitoring` (`is-warn`, `Active` triage), `MIN_H = 300` panel resize containment, transparent floating `.hsw-lane-footer`, `.hsw-standby-veil`, `MissionPhaseHud`, `Notes` filter with zero-shift disabled `0`-count pills, `?viewer=` attachment propagation, and `15.0.0` version lockstep across all manifests, skills, backend modules, and tests.

## [14.0.0] - 2026-12-08 — Vision-Only Primary, Mandatory `@coordinator` + Helpers & Unconditional Profile Quarantine

- **Mandatory `@coordinator`, Coordinator Helpers & Nested-Tree Independent QA Close Gate (`policies.py`, `bus.py`, `schemas.py`, `tools.py`, `loop_driver.py`).** Enforced `@coordinator` (`role="coordinator"` listed first in `HIVE_SPAWN`) as the sole valid root swarm launch target (`hive_spawn` rejects direct root specialist spawns and removes Primary post-@coordinator bypasses while permitting `@coordinator` nested `@lead` sub-swarms). Formalized `COORDINATOR_HELPER_ROLES = {"lead", "planner", "secretary"}` (`domain-lead`/`sub-lead` aliases, tightened `planner` `_COORDINATOR_COORD_GLOBS` defaults with explicit `paths` overrides, removed `"notes"` from `secretary`/`librarian` toolsets), split `loop_driver.compile_work_packet` cleanly between root `@coordinator` (Helpers + QA + pushback) and child `@lead` sub-swarms (rolling up strictly to parent `@coordinator`), and enforced `bus.scope_verification_summary` on non-forced root `hive_scope(close)` so writer steps anywhere in the scope tree require an independent `can_judge` `PASS` verdict or judge-backed converged `hive_review` (`auditor`/`verifier`/`breaker`/`critic`).
- **End-to-End Vision-Only Primary, Anti-Solo-Hero Discovery Lock & Automatic Pushback Reopen (`__init__.py`, `bus.py`, `tools.py`, `loop_driver.py`, `packages/desktop/plugin.js`, `packages/desktop/.hermes-package.json`).** Engaged Stage-1 `_SWARM_DISCOVERY_SESSIONS` after root Primary `skill_view`/`tool_describe`/`tool_search` on swarm tools while keeping cold Stage-0 single-step chats at `$0` / `0` DB files, kept Vision-Only Primary enforcement active across both open and non-cancelled closed/closing root scopes (including post-restart and decoded `powershell -EncodedCommand` / `cmd %VAR%` checks), added `bus.scope_reopen` + `hive_scope(action="reopen")` + automatic reopen on `hive_post(to="coordinator", ...)` (`lineage_update_root_state`, `loop_driver.clear_intentional_cancel`, `scope.reopened` / `lifecycle.scope_reopened`, resuming exact `@coordinator` `child_session`), and updated `packages/desktop/plugin.js` (`14.0.0`) so reopened swarms transition cleanly across `Overview`, `Members`, `Graph`, `Timeline`, and `SwarmActionButton`.
- **Unconditional Profile Quarantine, Unclipped Turn-1 Skill Descriptions & Clean Framing (`__init__.py`, `plugin.yaml`, `skills/swarm/SKILL.md`, `skills/swarm-cooperation/SKILL.md`, `tests/test_v14_vision_primary.py`).** Blocked swarm orchestration writes into global `MEMORY.md`/`USER.md` (`memory` batch `operations[]`/flat plus `write_file`/`patch`/`terminal`/`execute_code` AST string-splitting & opaque-write checks) and `skill_manage` / `$HERMES_HOME` runtime skill/plugin mutations (batch `operations[]`, `category`, frontmatter `name:` shadowing, and AST string concatenation) unconditionally across all sessions while preserving personal notes, deletions, and cold dev-repo edits; populated `ctx.register_skill(..., description, frontmatter)` with unclipped (`58` / `57` char) `v14.0.0` Vision-Primary descriptions; aligned existing tests and added `tests/test_v14_vision_primary.py`.

## [13.2.0] - 2026-12-08 — Generalized Marketplace Skills, Universal Orchestration Guidance & Structural Board Dispatch

- **Clean Generalized Marketplace Skills & Orchestration Guidance (`plugin.yaml`, `skills/swarm/SKILL.md`, `skills/swarm-cooperation/SKILL.md`, `tools.py`, `loop_driver.py`, `__init__.py`, `bus.py`, `packages/desktop/plugin.js`, `packages/desktop/.hermes-package.json`).** Removed all incident- or workaround-specific phrasing from bundled skills (`SKILL.md` <= 24 lines, `swarm-cooperation` <= 18 lines), `_DYNAMIC_ORCHESTRATION_GUIDANCE`, and `compile_work_packet` (`worker_comm_tip`) while keeping automatic runtime tool-error recovery intact inside `__init__.py`. Standardized concise universal guidance (coordinator-led multi-phase execution via `hive_spawn`, live schema/hook authority over older notes, one local tool per call, targeted `patch` edits on existing files, and `hive_post` blocker reporting) and bumped all manifests and modules to `13.2.0`.
- **Structural Board Dispatch on `hive_spawn` (`tools.py`, `tests/test_v13_dynamic_session_isolation.py`).** Added `_concise_dispatch_objective` and `_record_spawn_dispatch_msg` inside `hive_spawn` so every freshly launched teammate (`launched=True`, excluding queued/deferred/reused spawns) immediately posts a clean single-line `kind="info"` assignment message (`Assigned @<name> (<role>) — <objective>`, stripped of markdown syntax and capped cleanly at `160` objective chars) with zero duplicate wakes, ensuring the Board feed stays live from swarm launch. Updated version/guidance tests and added regression checks enforcing zero project-specific strings and immediate spawn dispatch behavior.

## [13.1.0] - 2026-12-08 — Windows Write-Lockout Shield, Coordinator Flow, Relative Artifacts, Honest Cancel States & Live Gateway Push

- **Windows `write_file` Lockout Shield, Coordinator Guard Symmetry & Residual `P2` Shell Guards (`__init__.py`, `plugin.yaml`, `skills/swarm/SKILL.md`, `skills/swarm-cooperation/SKILL.md`).** Detected upstream `stale_write_blocked` / `partial view` / `offset/limit pagination` / `has not seen its full current content` failures on attempt #1 in `_on_post_tool_call` and queued an immediate 1-shot `patch(...)` recovery hint via `_on_pre_llm_call` while unifying all partial-read phrasings per file inside `_normalize_error_signature` (`stale_write_lockout:<basename>`). Fixed the asymmetric Primary guard (`__init__.py:6885-6893`) so swarms with specialist teammates and zero active `coordinator`/`lead` lanes never trap Primary with phantom `@coordinator` refusals. Filtered routine filesystem/inspection commands (`ls`, `find`, `wc`, `cat`, `mkdir`, etc.) out of automatic `evidence_record` capture (`_is_non_evidence_shell_cmd`), closed the 2 residual `P2` shell speedbumps (`powershell` `-EncodedCommand` UTF-16LE base64 decoding + inline `%VAR%` / `type` / `more` / `Get-Content` probes over internal swarm storage), bumped all manifests to `13.1.0`, and explicitly clarified in `SKILL.md` / `swarm-cooperation/SKILL.md` that older notes about `@coordinator` / `hive_wake` are obsolete and teammates should prefer `patch` over `write_file` overwrites.
- **Artifact Dedup, Workspace Root Extraction, Relative `hive_artifact` Paths & Modern `gateway run` Push (`bus.py`, `event_hub.py`, `tools.py`, `loop_driver.py`).** Updated `bus.artifact_add` to deduplicate non-blob (`sha256 == ""`) evidence and identical inline artifacts in place instead of creating repeated rows while still bumping `version` on changed text. Fixed `EventHub._broadcast_desktop` to detect active `gateway.run_api._ACTIVE_RUNNER` alongside `tui_gateway.server` so `emit_plugin_session_event` fires immediately during modern `gateway run`. Extracted explicit existing project paths from `goal` / `brief` / `paths` into `loop_spec.project_root` / `cwd` (`_extract_explicit_workspace_root`), resolved relative `hive_artifact(publish)` / attachment paths cleanly against all confined workspace/scratch/`facts["workspace"]` roots while preserving `..` confinement, strengthened `_DYNAMIC_ORCHESTRATION_GUIDANCE` (`@coordinator` kickoff + 1 `hive_spawn` per call + `hive_post` updates), and added concise `patch` + `hive_post` guidance to compiled worker packets in `loop_driver.compile_work_packet`.
- **Honest Cancelled States, Clean `Files` / `Blackboard -> Checks` & Root Primary Labeling (`board_state.py`, `packages/desktop/plugin.js`, `packages/desktop/.hermes-package.json`).** Mapped `skipped` non-race steps to `"cancelled"` (keeping won `race_group` losers `"superseded"` so won races stay `"done"`), exposed `cancelled` + `scope_cancelled` across status/overview/workstreams/graph, labelled non-coordinator roots strictly `"primary"` instead of phantom `"coordinator"`, excluded `context_pack` (`brief:*`) and raw auto-captured `evidence` runs from `files.items`, deduplicated non-sha artifacts/checks cleanly, stripped `evidence:<hex>` slugs into readable command labels in `blackboard.checks`, and updated `packages/desktop/plugin.js` to render amber `Cancelled` / `Stopped` badges (`"1 of 3 done · 2 stopped"`), contextual `Blackboard` subtitles, humanized check titles, and `13.1.0` bundle metadata.

## [13.0.0] - 2026-12-08 — Dynamic Swarm Activation & Strict Session-Bound Multi-Tenant Isolation

- **Dynamic Activation, Inverted Opt-Out Guard, KV-Cache Sticky Prompts & Role-as-Tool Interceptor (`__init__.py`, `tools.py`, `plugin.yaml`, `skills/swarm/SKILL.md`, `skills/swarm-cooperation/SKILL.md`).** Replaced the legacy unprompted launch gate with `activation_mode` (`"dynamic"` default, `"explicit"`, `"slash_only"`): natural complex tasks can open a swarm without `/swarm` while simple single-step work creates zero swarm files (`0` DB opens on cold turns). Preserved deterministic opt-out blocks (`no swarm`, `single agent`, `don't use a swarm`, diagnostic questions, `/swarm stop`, whole-swarm `hive_scope(action="cancel")`) and turn-only `/swarm-status` gating, rejected untrusted `@file:` spoofing while re-enabling on explicit `/swarm`, added same-turn `post_tool_call` activation plus dynamic `orchestration_guidance` on newly opened scopes, froze `_system_prompt_section` per session after Turn 1 (`_STICKY_PROMPT_MODE`) with append-only `_DYNAMIC_SWARM_REMINDER` for KV-cache safety, intercepted role names invoked as tool names (`tool_call(calls=[...])` or direct `designer`/`researcher` -> actionable `hive_spawn(...)` guidance), failed `is_swarm_opt_in_allowed` closed on empty `session_id` or unauthorized `parent_scope_id`, removed `/swarm-status` global room fallback, and returned `{}` from `get_live_telemetry("")`.
- **Per-Root-Owner Storage Partitioning, Zero-Payload Lineage & Unconditional Store Protection (`store_schema.py`, `bus.py`, `tools.py`, `watchdog.py`, `loop_driver.py`, `__init__.py`).** Partitioned swarm databases, CAS blobs, and lane scratch under `swarm-bus/sessions/<owner_key>/` (`swarm.db`, `blobs/<root>/`, `scratch/<scope>/`) routed by a zero-payload `session_lineage.db` (`session_routes`, `scope_routes`, `active_roots`), bounded pooled handles via `_POOL_MAX_PER_THREAD = 2` with `close_and_checkpoint` (`wal_checkpoint(TRUNCATE)`) for clean Windows teardown, filtered closed scopes out of `scope_of_session`, restricted `fact_query(..., project_key=...)` to same root/owner partitions, validated `swarm-blob://` authority scopes, blocked all raw `swarm-bus/` (including `?mode=ro` SQLite inspection), `session_lineage.db`, `audit.log`, and foreign/legacy `scratch/` reads and writes across both cold and active sessions, removed cross-scope suffix fallback in `resolve_member`, updated `watchdog` to sweep active partitioned roots via `lineage_active_roots` while ignoring stale legacy `swarm_bus.db`, and stamped `root_owner_session` across lifecycle events.
- **Session-Scoped EventHub, WebSocket Hardening & Desktop Multi-Swarm Isolation (`event_hub.py`, `board_state.py`, `dashboard/plugin_api.py`, `packages/desktop/plugin.js`, `packages/desktop/.hermes-package.json`).** Routed live desktop push updates through session-scoped `emit_plugin_session_event` (`0` global broadcasts), hardened `/ws` against cross-site WebSocket hijacking (`_ws_origin_allowed` HTTP 403 / WS `1008` rejection), blocked mid-socket `subscribe.viewer` / `subscribe.stored_session` switching, prevented cross-tenant wakeups on idle tabs via `_hub_event_matches_viewer` and `stored_session` / `normalize_viewer_aliases`, switched first dynamic `scope.opened` `/ws` delivery to `0ms` coalesce, aligned sealed-review `[blinded]` redaction in `board_state.py`, wired `root_swarm_id` through `_session_telemetry_map` and `_scope_cost_map`, enforced session-filtered live streams and `3500ms` Electron HTTP poll fallback plus `focusedSessionId` / scoped `headSeq` tracking in `packages/desktop/plugin.js`, bumped all version manifests to `13.0.0`, and added comprehensive `test_v13_dynamic_session_isolation.py` coverage.

## [12.0.0] - 2026-12-08 — Marketplace-Flagship ADE, 4 New Blackboard/Task/Artifact/Review Tools, 25 Roles, Visual Cockpit & Latency Fixes

- **9-Tool Orthogonal ADE Surface & 3 Idempotent Tables (`store_schema.py`, `bus.py`, `schemas.py`, `tools.py`, `plugin.yaml`, `__init__.py`).** Added `V12_TABLES` (`facts`, `artifact_annotations`, `reviews`) under `ensure_v12_schema(conn)` (`10` total tables, `0` triggers, `0` views) and expanded the static plugin surface from `5` to `9` disjoint `hive_*` tools (`9 + 7` disjoint against `antigravity-hermes-bridge`, zero collisions): `hive_memory` (`put|query|verify|retract` with monotonic `since_id` and cross-session `project_key` carryover), `hive_artifact` (`publish|list|fetch|slice|annotate` with line-range and bounding-box anchors), `hive_task` (`dag|claim|split|lease|checkpoint` with atomic SQLite WAL CAS self-claiming, subtask `depends_on` rewiring, and direct peer lease transfers), and `hive_review` (`open|critique|vote|resolve|status` with sealed-bid vote/critique blinding while `open` and automatic quorum convergence across rounds). Kept `25` canonical `ROLE_PROFILES` (`+ debugger, security, perf, devops, editor, critic, synthesizer`) across `HIVE_SPAWN`, registered both `"swarm"` and `"swarm-cooperation"` skills in `register(ctx)`, fixed `/swarm-status` launch guidance, and added static live-schema precedence guidance in `_ROOT_PROMPT_PREFIX`.
- **StarHop Root-Cause, Speed & Lifecycle Fixes (`policies.py`, `loop_driver.py`, `tools.py`, `bus.py`, `__init__.py`, `watchdog.py`).** Narrowed `policies.resolve_child_toolsets` to `profile.allowed_toolsets` plus explicit step opt-ins and added `disallowed_parent_mcp_toolsets` + `_with_parent_disabled_toolsets` so worker builds no longer inherit unrelated parent toolsets or MCP servers. Added `RoleProfile.default_reasoning_effort` and forwarded `override_reasoning_effort` / `override_service_tier` through `loop_driver._build_child_kwargs`. Fixed the teardown `is_live` race by marking exiting runners in `drain_steer_tickets_for_session` so `wake_teammate` never flips departing workers back to `active`; excluded the caller session in `cancel_scope_runners` / `_silence_scope_runtime` and added cooperative retire drain timers (`_schedule_retire_grace_cancel`) on terminal steps. Fixed `_infer_hive_tool_from_args` explicit action-enum precedence ahead of heuristic `summary+target`, blocked recursive empty nested `tool_call` envelopes in active swarms while preserving cold sessions, smoothly coerced non-reviewer self-step `hive_submit(outcome="pass")` to `"done"`, appended per-lane `scratch_dir` to explicit writable `allowed_paths`, deduplicated `artifact_add` / scope digests by `(scope_id, sha256)` + extensionless filename stem without appending `#sha8` suffixes, and excluded coordinator overhead steps from `Completed X/Y` scope digests.
- **Zero-Slop Calm Envelopes, `Files` / `Blackboard` / `Timeline` Projections & Enlarged `40×40` Cockpit (`tools.py`, `board_state.py`, `dashboard/plugin_api.py`, `packages/desktop/plugin.js`, `packages/desktop/.hermes-package.json`).** Removed internal DB/runtime keys (`vision_anchor_json`, `plan_json`, `loop_spec_json`, `watchdog_state_json`, `child_session`, `subagent_id`, `to_sessions`, `wake_results`, `attachments_json`, `git_tree_sha`, `scope_ids`, `session_ids`, and legacy `hive_scope(plan)`), pruned dead helpers (`kind_of_member`, `scope_tree`, `_clean_evidence_cmd`, `_int_list`, `_resolve_parent_session`, `_bridge_kanban`, `stream_snapshots_for_sessions`, `_live_telemetry_fn`, `_session_models_from_state_db`), aligned `STALL_AFTER_SECONDS = 120`, and removed `/transcript` `"source"`/`"note"` prose plus legacy note-app and coordinator role alias checks in `board_state.py`. Added `files`, `blackboard`, `graph.timeline.lanes`, and `graph.timeline.critical_path_steps` slices (resilient on pre-v12 DBs), `annotations` on `GET /artifact`, and `is_watchdog` scrubbed escalation summaries. Upgraded `packages/desktop/plugin.js` with enlarged `40×40` WAAPI workstation mascots across all `26` roles (`primary` + `25` specialists), `Files` tab, `Blackboard` panel, `Timeline` waterfall mode, `Ctrl+K` command palette + JSON bundle export, WebSocket-to-HTTP fallback, zero-slop standby badges (no `$0` labels), stripped redundant `Arguments` blocks below `InlineDiffBlock`, symmetric English/Arabic copy polish, and full isolated `test_v12_flagship_ade.py` + `tests/` verification.

## [11.0.0] - 2026-12-08 — Agentic Development Environment, Honest Statuses, Lazy Windowing & Persistent Watchdog

- **Persistent Watchdog Mute, Execution-Only Epochs & Full Runtime Silencing (`store_schema.py`, `bus.py`, `watchdog.py`, `loop_driver.py`, `tools.py`, `__init__.py`).** Added idempotent `_V11_COLUMNS` migrations on `scopes` (`watchdog_state_json`, `watchdog_muted`, `domain_profile`), exported `scope_watchdog_state_get`, `scope_watchdog_state_set`, `scope_set_watchdog_muted`, and tree-wide `scope_cancel`, and hardened `scope_close(force=True)` to skip non-terminal/`failed`/`blocked` steps, resolve open escalations, retire roster, clear claims, and mute watchdog checks. Updated `watchdog.py` to persist nudge budgets and muted state across restarts, ignore raw `MAX(messages.id)` in `_scope_progress_epoch`, omit superseded steps in S2/S5, and emit human `[Watchdog Pause]` escalations with persistent mute without waking Primary. Added `loop_driver._silence_scope_runtime` and `__init__.cancel_settled_timers_for_sessions`, wired scope-wide `hive_scope(action="cancel")` (and `close`), prevented `_delayed_wake` from waking closed scopes, unmuted watchdog strictly on explicit execution (`hive_spawn`, `steer`, blocked reactivation), and surfaced `gate_eval` blockers on completion.
- **Schema, Tool-Call Envelope, Shell Path Expansion & Relay Resilience (`schemas.py`, `bus.py`, `tools.py`, `__init__.py`).** Preserved 5 disjoint `hive_*` tools (`42` flat parameters): declared `force`/`domain` and optional/nullable `target` on `HIVE_SCOPE`, `step_id` + 18 roles on `HIVE_SPAWN`, `channel` + `"blocking"` urgency on `HIVE_POST` (in `bus.URGENCIES`), and `targets` + comma-separated `target` multi-verdicts on `HIVE_SUBMIT`. Fixed `hive_post(to="human", resolves=...)` to avoid conflicting with decision openings, improved role verdict rejection hints, hardened `_maybe_repair_tool_call_envelope` against repetition-noise tails (`1796023`), omitted `arguments` wrappers, and nested `{"arguments": {"calls": [...]}}` envelopes, blocked empty `{}` `tool_call` payloads inside active swarms while keeping cold non-swarm sessions untouched, anchored relative `cd` directories and POSIX `$VAR` / `$SCRATCH` / `$TMPDIR` expansions to `(base_cwd, project_root)` so `cd ../../outside` and `/etc` writes stay blocked, blocked mutating file/shell/`execute_code` writes to installed `plugins/hermes-swarm`, `desktop-plugins/hermes-swarm`, and bundled `swarm` / `swarm-cooperation` skills across active and post-close swarms, and suppressed benign `Hermes Relay session is closing` log spam via `_ClosingRelayNoiseFilter`.
- **Honest Live-First Workstream, Step & Judge Lifecycle (`bus.py`, `tools.py`, `loop_driver.py`, `board_state.py`, `watchdog.py`).** Added `step_supersede_lane_failures` (covering `failed`, `blocked`, and frozen `'waiting'` steps on replacement `hive_spawn` and `PASS` verdicts, aligned with `watchdog._is_superseded_step`), `step_reactivate_blocked_for_member` (and `'blocked'` reactivation across `_resolve_non_human_escalations_tx` / `wake_teammate`), `"frozen": True` metadata on `step_retry_or_freeze`, persisted `verify_of_step` + verdict-artifact fallback so dynamic `FAIL` verdicts trigger retries, and read-only no-command `gate_eval` immunity against invalidated pre-fix evidence. Updated `board_state.py` (`_step_is_superseded`, `_summarize_ws_state`) to enforce strict `active > review > blocked > waiting > done > queued` precedence with `has_issues`/`issue_count`, outrank stale failures with newer `done` steps, keep active unread workers in `triage_tier="active"`, preserve all 18 `avatar_role` values, and emit `workstream_id`/`workstream_ids` on members and messages.
- **Latest-100 Lazy Windowing, Tool Correlation & Cockpit Actions (`event_hub.py`, `loop_driver.py`, `board_state.py`, `dashboard/plugin_api.py`).** Wrapped child `tool_start_callback` and `tool_complete_callback` with `EVENT_HUB.stream_rekey_tool` to track canonical `tool_call_id`s, updated `EventHub.begin_iteration` to clear completed `recent_tools` while retaining active running tools and incrementing `iter_seq`, raised `/transcript` tool previews to `8000` chars, added chronological `before`/`limit=100` paging on `GET /transcript` and `board_before`/`board_limit=100` on `GET /state` (`board_has_older`, `board_oldest_id`, `board_total`), and added authenticated `action="dismiss_watchdog"` and `action="cancel_scope"` on `POST /say`.
- **Marketplace Generalization (`policies.py`, `tools.py`, `loop_driver.py`, `skills/swarm/*.md`, `tests/test_v11_ade.py`).** Added generalized `secretary`, `chore`, `planner`, and `analyst` roles (`18` total profiles) with word-boundary-safe `normalize_avatar_role`, `domain_profile` auto-inference (`auto|software|research|planning|design|writing|ops`), non-code / read-only task brief guidance, calm domain-neutral skills within line budgets (`LEAK_HITS=0`), aligned legacy assertions, and added `test_v11_ade.py`.
- **Desktop ADE Cockpit, Animated Pixel Avatars & Semantic Metric Chips (`packages/desktop/plugin.js`).** Upgraded `RoleAvatar` with a `32×32` pixel-art Hermes mascot portrait sprite engine across all 18 canonical roles + `primary` (`usePixelAvatarWaapi` with offscreen `IntersectionObserver` pause and `lite` parity), refined `AbsorbMetric` with compact frosted tapering chips across 7 `rgb()` tones (`TONE_PALETTE`), switched `Board` and `Live Session` (`buildLiveTurnEntries`) to chronological sticky-bottom feeds with `/state?board_before=...` and `/transcript?before=...` lazy loading and docked `Jump to latest` footers, rendered inline diffs and `+N lines` file creation blocks via `buildToolDiffMeta`, added clickable `workstreamFilter` pills across `Board`/`Members`, and enforced honest live-first workstream displays (`resolveWorkstreamDisplay`) with `Dismiss Watchdog` and `Cancel Swarm` actions.

## [10.0.0] - 2026-12-08 — Multi-Modal Swarm Vault, Autonomous Coordinator Close, 16-Parallel Cockpit & Stream Fixes

- **Iteration-Scoped Live Stream Reset, Commentary Collapsing & Non-Overlapping Footer (`event_hub.py`, `__init__.py`, `loop_driver.py`, `dashboard/plugin_api.py`, `packages/desktop/plugin.js`).** Added `EVENT_HUB.stream_begin_iteration` (`_on_pre_api_request`) to clear prior-round `assistant_draft` / `thinking_text` across LLM iterations while retaining `recent_tools` and `turn_started_ts`, separated semantic tool verb labels from `args_preview`, reset `LIVE_ACTIVITY` back to `kind="thinking"` whenever `_on_pre_tool_call` blocks a call, added `is_commentary` + `finish_reason` metadata on `/transcript` and `/ws` frames, rendered compact collapsible `TurnCommentaryCard` panels in `packages/desktop/plugin.js` without duplicating tool previews or hoisting stale drafts, and replaced the absolute `Jump to latest` overlay with flex-docked `.hsw-lane-footer` + `overflow-anchor: none`.
- **Clean Session Naming & `[System note: swarm ...]` Framing (`loop_driver.py`, `tools.py`, `__init__.py`).** Switched runtime wake headers to `[System note: swarm scope=... msg_id=...]` (and `step_ready=` / `final=1`), updated `_parse_swarm_notice` / `_parse_swarm_notice_details` while keeping backwards compatibility for `<!-- swarm ... -->` and `[swarm-notice ...]`, and invoked Hermes's native instant + async session titler once for `composer-pastes` `/swarm` openers in `_on_pre_llm_call` while stripping leading `/swarm `, preserving existing user/LLM titles, and leaving non-swarm sessions untouched.
- **Autonomous Coordinator Closure, `gate_eval` Alignment & DB/Skill Protection (`bus.py`, `tools.py`, `__init__.py`, `skills/swarm/*.md`).** Fixed `bus.gate_eval` and `_has_valid_verdict` to accept valid evidence/verdicts at `attempt >= step.attempt` while rejecting stale lower-attempt artifacts; enabled `@coordinator` to run `hive_scope(action="close", summary=..., attachments=[...])` autonomously and emit one `final=1` Completion Packet to Primary (allowed once on closed scopes and blocked on duplicate replay); routed child-scope freezes strictly to `audience="coordinator"`; blocked direct mutations to `swarm_bus.db` and bundled `swarm` / `swarm-cooperation` skills across Primary and worker sessions during active or recently closed swarms; and updated both skills with calm positive-framing closure guidance.
- **Content-Addressed Media Vault, Threaded Posts, Pit-of-Success Parsing & Room-Authenticated Media Endpoints (`store_schema.py`, `bus.py`, `schemas.py`, `tools.py`, `board_state.py`, `dashboard/plugin_api.py`, `packages/desktop/plugin.js`).** Added idempotent `_V10_COLUMNS` migrations (`steps.race_group`, `messages.attachments_json/reply_to/thread_id/urgency/pinned`, append-only versioned `artifacts` metadata); exported confined `blob_vault_dir`, `blob_store_file`, `blob_store_bytes`, and `blob_resolve` helpers with magic-byte MIME verification; auto-spilled `> MAX_BODY` messages to CAS blobs; expanded the 5 flat `hive_*` tools (`37` schema properties) with `attachments`, `reply_to`, `thread_id`, `urgency`, `pin`, `channel`, `pinned_only`, `parent_scope_id`, `parent_step_id`, and `race_group` plus `_unwrap_args`, `_parse_bool`, and JSON `_str_list`; allowed read-only `read_file`/`vision_analyze` inside the active scope's blob vault; and exposed room-authenticated `GET /artifact` + `GET /attachment` (`nosniff`, inert SVG text delivery, `10MB`/`2MB` caps) plus `AttachmentStrip`, `FileChip`, `InlineDiffBlock`, and `MediaLightbox` in Desktop UI.
- **16-Agent Scale, Relaxed Caps, Blinded `breaker`, Dynamic DAG Predicates, `race_group` & Cockpit Triage (`policies.py`, `bus.py`, `loop_driver.py`, `watchdog.py`, `board_state.py`, `packages/desktop/plugin.js`, `test_v10_next_level.py`).** Raised runtime caps (`MAX_BODY=64000`, `MAX_ARTIFACT_BODY=512000`, `RETAIN_MESSAGES=5000` with open-scope DELETE skip, `SWARM_MAX_MEMBERS=16`, `MEMBER_CAP_CEILING=32`, `DEPTH_LIMIT=6` enforced in `scope_open`, `MAX_ACTIVE_WORKERS=16`, `MAX_TREE_ACTIVE_WORKERS=24`, `/transcript` `512KB`/`2MB`, `FEED_LIMIT=600` backend / `160` UI); removed write sweeps from `claim_conflicts_prefix` and moved `bus.sweep_expired_claims` into `watchdog.run_once`; added blinded `breaker` role (`14` profiles) with maker-prose stripping, read-only `race_group` sibling cancel, `all`/`any`/`quorum`/`on_fail` DAG predicates across `bus.py` + `loop_driver.py`, fractal `scope_rollup_to_parent`, 3x normalized error-signature loop breaking, Desktop 3-pill Triage + sparklines + `Nudge`/`Pause`/`Resume` `/say` actions + 36-node `dep_edges` graph, and comprehensive `test_v10_next_level.py` coverage.

## [9.0.1] - 2026-12-08 — Hermes Desktop `composer-pastes` `/swarm` Opt-In Extraction

- **Strict `composer-pastes` Opt-In Parsing (`packages/plugin/__init__.py`, `test_v90_google_craft.py`).** Updated `_is_explicit_swarm_opt_in_message` with `_extract_message_text`, `_split_user_body_and_composer_pastes`, `_is_composer_paste_ref`, and `_is_opt_in_text_segment` so long `/swarm ...` prompts wrapped by Hermes Desktop into `--- Attached Context ---` under `@file:.../composer-pastes/pasted_content_*.txt` opt in cleanly across initial turns and history replays (including nested fences and Windows paths), while keeping non-paste `@file:` attachments (`README.md`, `docs/notes.md`), `..` traversal paths, non-`pasted_content_*` files, questions, and outer user negations strictly blocked. Added `test_v901_composer_paste_opt_in_and_file_attachment_isolation`.

## [9.0.0] - 2026-12-08 — Google-Grade 5-Tool Surface, Invisible Plumbing, Structural Coordinator Delegation & `owner="primary"` Healing

- **Calm 5-Tool / 24-Parameter Public Surface (`packages/plugin/schemas.py`, `plugin.yaml`, `tools.py`, `__init__.py`).** Consolidated the 8-tool / 64-parameter API into 5 self-explanatory tools (`hive_scope`, `hive_spawn`, `hive_post`, `hive_inbox`, `hive_submit`) registered across `swarm-manage`, `swarm-collab`, and `swarm-leaf` (keeping `hive_wake`, `hive_claim`, and `hive_escalate` as internal-only compatibility handlers in `tools.py` `LEGACY_TOOL_HANDLERS`). Removed internal DB parameters (`owner`, `tier`, `step_id`, `parent_step_id`, `max_members`, `force`, `include_messages`, `steps`, `requires_verdict`, `ephemeral`, `durable`, `model_tier`, `acceptance_cmd`, `wait`) and `OPT-IN ONLY` screaming from LLM tool descriptions; enforced `is_swarm_opt_in_allowed` strictly on runtime sessions (including `platform="subagent"` children and cold `_on_pre_verify` zero-DB/zero-thread checks) and added atomic per-session root auto-open (`bus.scope_get_or_open_root` + `_session_open_lock`). Unified `hive_post(decision=True, to=..., resolves=..., grant_paths=...)` (with canonical compacted coordinator resolution and non-root `to="human"` downgrade), `hive_submit(outcome="done"|"pass"|"fail"|"blocked"|"needs_info", target="@name")` with full `'blocked'` lifecycle persistence across `store_schema.py`/`bus.py`, `hive_scope(action="retire"|"cancel", target="@name")`, and queued `hive_spawn(depends_on=["@name"])` steps that auto-launch upon dependency completion.
- **`owner="primary"` Immunity & `board_state.resolve_room` Healing (`packages/plugin/tools.py`, `board_state.py`).** Prevented `hive_scope(action="open")` from overwriting root `scopes.owner_session` with literal role aliases (`"primary"`, `"owner"`, `"user"`, `"coordinator"`, `"lead"`), raised `goal`/`constraints`/`acceptance` caps to `16000` chars, and updated `board_state.resolve_room` + `_viewer_belongs_to_root` + `state_payload` to resolve viewers via `roster.root_parent_session_id` and `loop_spec_json.owner_route_key` while keeping partial-suffix and unknown-viewer isolation intact.
- **Structural Coordinator Clamping, Smoke-Check Compatibility & Softened Primary Guard (`packages/plugin/policies.py`, `loop_driver.py`, `__init__.py`).** Clamped `coordinator`/`lead` `resolve_effective_write_policy` (when `not allow_code_writes`) to coordination files (`docs/**`, `*CONTRACT*.md`, `*HANDOFF*.md`, `*SPEC*.md`, `*RFC*.md`, `README.md`) plus explicit lane scratch (`HERMES_HOME/cache/scratch/<scope>/<lane>`), setting `can_mutating_shell=False`, rejecting `..` traversal / bare `/scratch` repo escapes, always preserving coordinator access to its own lane scratch directory even when spawned with empty `paths`, and closing V4A `patch` (`Patch`), AST `getattr(builtins, 'open')` / `subprocess` / `importlib` `execute_code`, and `terminal` (`sed -i` / `python -c`) bypasses. Replaced `_is_coordinator_sleep_poll` to allow bounded `(python server.py &) && sleep 3 && curl` readiness probes while blocking infinite loops, and allowed active-team Primary sessions calm read-only spot-checks (`read_file`, `search_files`, `vision_analyze`, `ls`, `git status`).
- **Audience-Isolated Zero-Leakage Skills, Untruncated Packets & Calm Runtime Copy (`skills/swarm/SKILL.md`, `skills/swarm-cooperation/SKILL.md`, `loop_driver.py`, `watchdog.py`, `__init__.py`, `bus.py`).** Rewrote `swarm/SKILL.md` (`24` lines, Primary launcher guidance banning user-facing plumbing leaks) and `swarm-cooperation/SKILL.md` (`18` lines, active collaboration norms), collapsed `_ROOT_PROMPT_PREFIX` to 2 lines and `_SWARM_LAUNCH_TEXT` to 1 calm sentence, stopped `compile_work_packet` (`WORK_PACKET_MAX_CHARS = 32000`) from clipping goals/constraints/acceptance while explicitly reassuring depth-1 coordinators that turn-end parking auto-wakes on peer activity, switched owner/escalation notices to compact `<!-- swarm scope=... msg_id=... [bseq=...] -->` HTML framing (vetoing resolved multi-scope notices cleanly in `_stale_notice_block_reason`), rewrote `watchdog.py` S1–S5 alerts in calm prose, updated `_hermes_home_dir` Windows fallback (`hermes_constants.get_hermes_home()` + `%LOCALAPPDATA%/hermes`), and added `test_v90_google_craft.py` regression + anti-leak prompt-hygiene coverage.

## [8.2.2] - 2026-12-08 — Non-Closing Digest Wave Locks, Resume-Safe Coordinator Claims & Headless Chrome Cleanup

- **Non-Closing Digest `wave_fingerprint` Locks & Stranded-`closing` Recovery (`packages/plugin/bus.py`, `loop_driver.py`).** Replaced the overloaded `scopes.state='closing'` side-effect in `scope_claim_digest` with an atomic SHA-256 `wave_fingerprint` persisted in `artifacts.meta_json` (`loop_driver._upsert_digest_artifact`), keeping multi-wave scopes `state='open'` after emitting a wave digest while preserving single-winner idempotency for identical step sets. Updated `scope_mark_closing` to distinguish active two-phase closes (`_ACTIVE_CLOSING_MARKS`) from stranded `'closing'` rows so crashed closes self-recover cleanly, and added regression tests in `test_scopes_loop_v7.py` and `test_v82_watchdog_antistall.py`.
- **Coordinator No-Root-Claim on Initial Spawn & Resume Wake (`packages/plugin/__init__.py`).** Extended `_claim_concrete_allowed_paths` and `_on_subagent_start` (including resume wakes) to skip auto-claiming coordinator `allowed_paths`, preventing root folder claims from deadlocking child file spawns across multi-wave wakes.
- **Scoped Headless Chrome Tab Cleanup & Artifact/Server Hygiene (`packages/plugin/__init__.py`, `tools.py`, `skills/swarm-cooperation/SKILL.md`).** Tracked per-scope loopback/`file://` browser targets in `_SCOPE_BROWSER_URLS` (with zero tracking on non-swarm sessions) and added `cleanup_scope_headless_tabs` invoked on `hive_scope(action="close")` and `_shutdown_runtime()`, reading `HERMES_HOME/browser-profile{/chrome}/DevToolsActivePort`, verifying `/json/version` `webSocketDebuggerUrl` against `DevToolsActivePort`, and closing only matching non-blank `type=='page'` tabs. Added Rule 8 (`Disjoint Artifact Folders`) and Rule 9 (`Browser & Server Cleanup`) to `packages/plugin/skills/swarm-cooperation/SKILL.md`.

## [8.2.1] - 2026-12-08 — Top-Layer WAAPI Arcade Gamification, Reduced-Motion Immune Physics & Stable `/ws` Telemetry

- **Top-Layer Fixed Overlay & Reduced-Motion-Immune WAAPI `<AbsorbMetric>` (`packages/desktop/plugin.js`).** Replaced CSS `@keyframes` counter flight (which Windows `SPI_GETCLIENTAREAANIMATION=0` and Electron's `0.01ms !important` `@media (prefers-reduced-motion: reduce)` rule collapsed silently) with Web Animations API (`element.animate()`) + `rAF` 4-beat synchronized choreography anchored inside a singleton `popover="manual"` / fixed top-layer `.hsw-fx-layer` (`z-index: 2147483000`). Escapes host `.composer-fade` (`overflow-hidden`), `.hsw-rows` (`overflow-y: auto`), and card `overflow-x: clip`; tracks `_activeChips` to stack colliding neighbor pills cleanly into opaque dark-tinted vertical tiers; triggers Beat 4 arrival-synced `rAF` odometer roll-up, WAAPI spring bounce, resetting semantic glow, and pill-hugging radial impact halo; adds scroll-viewport clamping inside `.hsw-rows` / `.hsw-feed-body`; and adds a persisted `FX` / `FX Lite` toggle in `Head` (`localStorage['hsw:fxMode']`, zero `prefersReducedMotion()` silent kill-switch).
- **High-Precision Counters, Universal Coverage & Clean Collapsed/Expanded Parity (`packages/desktop/plugin.js`).** Increased `num()` precision (`>=1M` -> 3 decimals, `10K–1M` -> 2 decimals, `<10K` -> integer) so mid-turn increments visibly tick; added WAAPI `<StatusPulse>` on `Foot` status transitions + `<FootUpdated>` ticker; kept `/ws` telemetry active while collapsed and rendered adaptive telemetry counters on collapsed `Band` (`animate: !expanded` to prevent duplicate chips when `Panel` is open); merged live `telFor` member telemetry into `WorkstreamCard`; and wrapped `Overview` `skippedTasks` + `GraphHoverInspector` counters cleanly.
- **Stable `slice_revs["overview"]` & `cacheHitRate` Signature (`board_state.py`, `plugin_api.py`).** Stripped volatile per-second `claims_summary.active[*].expires_in` ticks from `_slice_hash` while keeping `expires_in` in payloads (stopping spurious `WS_CATCHUP_S` full-overview patches), and included totals/per-member `cacheHitRate` in `_tele_signature` so standalone cache-% shifts emit live `/ws` patches.
- **Electron-Reduced-Motion Real-Chromium & SSR Regression Coverage (`packages/desktop/tests/browser_verify.mjs`, `surface.test.mjs`).** Expanded `surface.test.mjs` (`76` checks) and upgraded `browser_verify.mjs` (`52` checks) to enforce `reducedMotion: 'reduce'` + Electron's `.01ms !important` rule across consecutive burst flights, top-layer `.composer-fade`/`.hsw-rows` escape, `WorkstreamCard` live `telFor`, `StatusPulse`, collapsed `Band` telemetry, `FX` / `FX Lite` reload persistence, zero horizontal overflow across `280px–1200px`, Graph progression, and `LaneDetail` live streams.

## [8.2.0] - 2026-12-07 — Google-Swarm Self-Healing Watchdog, Anti-Hijack Guards, Dynamic `grant_paths` & Verifier Fallback

- **Self-Healing Background Watchdog (`packages/plugin/watchdog.py`, `bus.py`, `__init__.py`, `loop_driver.py`).** Added a deterministic `$0`-LLM-cost daemon monitor (`hermes-swarm-watchdog`) wired safely across `register(ctx)`, active `pre_llm_call` / `hive_scope(open)` / `spawn_step`, and `_shutdown_runtime()` (`stop(timeout_s=2.0)` with teardown respawn guard). Recovers dead-PID/stale active zombies (`S1`), wakes single unstickers on all-parked open scopes (`S2a` `[Watchdog: Scope Ready]` / `S2b` stranded steps, skipping `spawning`/`error` coordinators and never `@all`), nudges parked mid-step workers (`S3`), replays boot/post-restart `pending_wake=1` flags and unread direct DMs (`S4`, once per `root_id` per sweep), and reassigns stale non-human escalations on retired/broken holders (`S5`). Enforces a bounded LRU `(scope_id, progress_epoch, target)` 2-nudge ladder with `30s`/`60s` backoff before escalating strictly one tier (`worker -> coordinator -> parent_coordinator -> primary -> [Watchdog Pause]`), auto-resolves `[Watchdog Pause]` on owner `hive_spawn`/`steer`, and stays strictly dormant on cold profiles (`0` DB files / `0` threads), closed/human-paused scopes, fresh `LIVE_ACTIVITY` heartbeats, `$0`-parked coordinators with busy workers/child scopes, legacy non-opt-in scopes, and `>24h` abandoned scopes.
- **Step-Hijack Prevention & Coordinator Root-Claim Non-Deadlock (`tools.py`, `loop_driver.py`, `__init__.py`, `skills/*/SKILL.md`).** Rejects explicit `step_id` spawns targeting `active`, `done`, or `skipped` steps (even after assignee retirement) or mismatched `role_profile`/`lane_key`, persists `role_profile`/`lane_key`/packet BEFORE `compile_work_packet` (eliminating shifted `lane=` headers), matches `lane_key` placeholders cleanly in `_on_subagent_start`, and stops auto-binding prefix directory `claims` on `coordinator`/`lead` spawns so root `allowed_paths` no longer deadlocks child file spawns.
- **Standalone Verifier Completion, `M3`/`M9` Recovery & Primary Guard (`bus.py`, `tools.py`, `loop_driver.py`).** Fixed `_has_valid_verdict` to accept standalone `can_judge` verdicts and `_cmd_satisfies` to resolve `cd <dir> && <rel>` against `acceptance_cmd`; defaulted standalone judge steps to `requires_verdict=False`; added `@primary` fallback in `_wake_coordinator_on_leaf_submit` and invoked `on_step_completed` on standalone verifier submit; extended crash retry/freeze recovery (`M3`) to non-writer roles; persisted `pending_wake=1` before wake cooldown timers (`M9`); added `bypass_dedup` support; and normalized Windows backslash/case overlap checks in the Primary orchestrator guard.
- **Scoped `grant_paths`, AST `execute_code` Inspector, Stale-Notice Fix & Catchup Privacy (`schemas.py`, `bus.py`, `tools.py`, `loop_driver.py`, `__init__.py`).** Added validated authority-only `grant_paths` on `hive_post(kind="steer")` and `hive_wake(action="steer")` (rejecting empty auth, multi-target/non-steer, wildcards, `..`, system/out-of-workspace paths, live claims, and read-only roles). Replaced regex heuristics in `execute_code` inspection with an AST analyzer (`_inspect_execute_code`) preventing nested-paren/Path/sqlite3/zipfile bypasses while eliminating math/comment false positives. Prevented sibling escalation resolution from wiping unread `need_decision` reports (`_stale_notice_block_reason`), added cold-DB zero-write guard on `_system_prompt_section`, and preserved private direct DM privacy on `hive_inbox(since_seq=0)`.

## [8.1.0] - 2026-12-07 — Zero-Freeze 148× Realtime Speedup, Zero-Overflow Chromium-Verified UI, Live `<AbsorbMetric>` & Generalized Brownfield Discovery

- **148× Backend Speedup (`1,735ms -> 11.7ms`), Non-Blocking `EventHub` & `stream.settled` Handoff (`board_state.py`, `plugin_api.py`, `event_hub.py`, `__init__.py`).** Eliminated the `O(len(sys.modules))` Win32 `Path.resolve()` syscall storm via `O(1)` `_SIBLING_CACHE` / `sys.modules.get()` module resolution and cached `_plugin_modules()`. Slimmed `/state` patches by bounding embedded artifact previews (`<=200`/`400` chars) and moving verbose streaming blobs (`thinking_text`/`assistant_draft`) out of `members[]` and `slice_revs["activity"]`, cutting payload size ~82%. Replaced blocking `_broadcast_desktop` lock holds in `event_hub.py` with a non-blocking daemon bridge worker + bounded priority queue (`100ms` delta / `400ms` telemetry-activity coalescing), tuned `/ws` coalescing (`WS_COALESCE_S=0.25`, `WS_CATCHUP_S=8.0`), ignored raw `*.delta` hub wakes on `/ws`, defaulted `include_tools=True` on `lane_delta`, exposed shared monotonic `(stream_gen, seq)` cursors, and added `stream.settled` `2.5s` turn-end grace in `__init__.py` so member streams never blink empty before `state.db` commits.
- **Zero-Freeze Persistent `/ws` + `StreamingProse`, Unclustered Graph Synthesis & Visible Repeat-Flashing `<AbsorbMetric>` (`plugin.js`).** Removed `watchedSession` from `useSwarmEvents` dependencies so expanding, tab-switching, or clicking members never tears down or re-dials `/ws` or Electron IPC tickets. Fixed `{type:"ready", ok:false}` throttling startup polling to `25s`, enforced monotonic server `(stream_gen, ts)` fencing in `setLiveStreamSnapshot` / `applyLiveStreamEvent`, bypassed heavy settled-Markdown parsing during live deltas via `StreamingProse`, and synthesized fallback workstream clusters in both `board_state.py` and `HiveCanvas` so Graph never freezes on a lone `Coordinator` node even before worker `steps` exist. Fixed `<AbsorbMetric>` / `<DualAbsorbMetric>` permanent `.is-imp-*` color lock via transient `440ms` flash reset, lengthened `@keyframes hsw-absorb-dive` (`680ms` readable apex hover + dive + impact pop), escaped host `composer-fade` (`overflow: hidden`) via `Band` `placement={expanded ? 'compact' : 'below'}`, added `metricKey` cross-tab/collapse continuity + 2-decimal millions (`3.68M`), and rebuilt card/drawer/scrubber CSS (`@container hsw-card`, `overflow-x: clip; overflow-y: visible`, global flex/ellipsis containment) for `0px` horizontal overflow across `280px–1920px`.
- **Permanent Real Headless Chromium Gate & Hardening (`packages/desktop/tests/browser_verify.mjs`, `surface.test.mjs`, `test_v81_realtime_brownfield.py`).** Added Playwright Chromium verification asserting `0px` horizontal overflow across `340px`, `480px`, `760px`, and `1200px`, live multi-update `<AbsorbMetric>` spawn/dive/flash/reset-to-rest physics without host clipping, live `Volt Cascade` Graph progression, and 10KB streaming deltas.
- **100% Vendor-Neutral 4-Path Vision Triage & Archetype 0 Brownfield Discovery (`skills/*/SKILL.md`, `loop_driver.py`, `__init__.py`).** Stripped all brand-specific wording across skills, work packets, and root prompts; added **Path 1–4 Adaptive Vision Triage** (`Path 3` Brownfield Discovery with `read_only=True` and `@primary [discovery_ready]`, `Path 4` Warm Discovery → Execution handoff `@coordinator [approved]` keeping `$0`-parked teammates alive in the same scope), prepended **Archetype 0 (Brownfield Discovery & Sprint Planning)**, and updated `_reuse_existing_member` to sync `roster.role_profile`, `allowed_paths_json`, `toolsets_json`, and explicit `[ROLE/STEP ASSIGNMENT]` wake banners on cross-role promotion.

## [8.0.0] - 2026-12-07 — Marketplace 8.0: Realtime Live Sessions, Game-Feel Absorb Counters, Flexible 13-Role Playbook & Zero-Zombie Hardening

- **Zero-Freeze Realtime EventHub, Async `/ws`, Desktop `ctx.onEvent` & Upgraded `/transcript` (`event_hub.py`, `plugin_api.py`, `board_state.py`, `plugin.js`).** Built a singleton process-wide `EVENT_HUB` + `LIVE_MEMBER_STREAM` with priority-aware coalescing and sequence-gated `stream.clear` delivery to Hermes Desktop `plugin.hermes-swarm.*` events (`ctx.onEvent`). Eliminated event-loop blocking in `/ws` and `/events` via `asyncio.to_thread(...)`, sending `{type: "ready"|"hello"|"patch"|"lane_delta"|"heartbeat"}` diffs with structural query-cache reuse, automatic HTTP(S) `EventSource` fallback, `tool_calls` + `cost_usd` in `/telemetry` totals, `host.openSession(sid, { intent: "tab" })`, and incremental `/transcript?after=...&include_tools=true` returning structured `reasoning`, `tool_calls`, and `ToolLabel[]` metadata.
- **Hermes-Native Alive `LaneDetail` (`Live Session` | `Board Posts`, `plugin.js`).** Chronological sticky-bottom stream (fixing inverted order and REST storms), collapsible `ThinkingAccordion` (`startedAtByKey` persistent timer + calm resting opacity), paired `ToolRunGroup` / `ToolExecutionCard` (`calls[]` multi-call + `ToolLabel[]` unpacking, isolated `LiveElapsedTimer`, `GlyphSpinner`, `Command`/`Arguments`/`Stdout`/`Stderr`/`Result` + `CopyButton`), `stream.clear` tombstone protection, and retired-member live guards.
- **Universal AAA `<AbsorbMetric>` & `<DualAbsorbMetric>` Counter Physics (`plugin.js`).** 3-phase GPU-composited chip-dive physics (staggered spawn above counter -> downward `@keyframes hsw-absorb-dive` -> touchdown `rAF` count-up + CSS `linear()` spring pop `.is-impact-a/.is-impact-b` + semantic color/glow flash) wired across Band, Tabs, Breadcrumbs, Footer (`agents`, `posts`, `tool runs`, `tokens`, `$cost`, `% cache saved`), Overview (`done_only`/`active_total`, `WorkstreamCard`, `TeamCard`), `Members`, `LaneDetail`, and `GraphTab`, preserving `overflow: visible` anti-clipping and `@media (prefers-reduced-motion: reduce)`.
- **Named `@container` Responsive Architecture (`320px..1440px+`), Narrow/Zoomable Graph & Plain-English UX (`plugin.js`, `board_state.py`).** Added named inline-size containers (`hsw-root`, `hsw-panel`, `hsw-drawer`) with 2-row narrow cards, `<pre>` containment, wide desktop 2-col grids & side-by-side `Members` master-detail split, `@starting-style` card transitions, `<460px` Compact Graph layouts + `[−] [Fit] [+]` zoom + bottom-left `GraphHoverInspector` + `slice_revs["graph"]` state hashing, generalized domain workstream classification, honest `summary_progress`, zero `seq N` / raw enum jargon in EN & AR, and auto-hiding `Pending handoffs` without `@@`.
- **13-Role `policies.py` Flexible Scoped Writes, Toolset Inheritance & Coordinator Playbook of Playbooks (`policies.py`, `skills/*/SKILL.md`, `loop_driver.py`, `tools.py`, `schemas.py`, `bus.py`).** Unified 13 canonical roles (`coordinator`, `lead`, `briefer`, `architect`, `strategist`, `librarian`, `researcher`, `coder`, `designer`, `documenter`, `auditor`, `verifier`, `refinery`) + aliases (`inspector`, `forensics`, `curator`, `leaf`, etc.), empowering scoped writes across `allowed_paths`, conditional `read_only=True` locks, and explicit `workstream` / `owner` parameters while preserving parent marketplace toolsets (`vision`, `obsidian`, `web`, `browser`, MCP servers) and strict `$0` Opt-In Isolation + Primary Iron Wall.
- **Deep Lifecycle, Escalation, SQLite WAL & Hook Hardening (`__init__.py`, `bus.py`, `loop_driver.py`, `tools.py`).** Unpooled hook SQLite hygiene + `_TX_DEPTH` `(id(conn), thread_id)` locking, true `$0` non-swarm isolation across telemetry/activity/`tool_call` hooks (`_NON_SWARM_SEEN`), `register(ctx)` reload safety, `pre_tool_call` malformed `tool_call` envelope repair + unwrapped `post_tool_call` evidence/streak tracking, Two-Phase bottom-up `scope_close` (`scope_mark_closing` + `scope_reopen_from_closing` rollback + closing-scope `_on_subagent_stop` guard), retired-assignee `step_clear_assignee` respawn + `spawn_step` Path-A rollback, dead-PID `'spawning'` vs `'active'` boot reconcile + `pending_wake` replay retry, `_COOLDOWN_TIMERS` tracking without double-counting bounces, atomic non-human `need_decision` auto-resolution across `hive_post` (coordinator/lead/addressee)/`step_submit`/`roster_retire`/`hive_escalate(up)`/`verdict_record`, mandatory judge `verdict`, `usage_pricing` real `cost_usd`, and 6 safe turn/interrupt/reset lifecycle hooks (`18` hooks total, zero `on_stream_*`).

## [7.2.2] - 2026-12-07 — Clean Zero-Token Coordinator Park, Step-Ownership Safety & Escalation Delivery

- **BUG-G1 — Clean `@coordinator`/`@lead` turn-end parking != crash (`__init__.py`).** `_on_subagent_stop` no longer treats a clean (`completed`/`done`/`ok`) non-`max_iterations` departure of `@coordinator`/`@lead` as a crash: leaves its step `'active'`, parks `roster` cleanly in `'waiting'` (`$0` tokens), opens zero phantom `need_decision` escalations, and suppresses false Primary wakes (`Teammate 'coordinator' exited with completed:...`). Adds a 1-shot `_COORD_SETTLE_NUDGED` safety-net wake if all non-coordinator steps are already terminal when `@coordinator` parks, and preserves real `step_id` on genuine crash escalations.
- **BUG-G2 — Leaf `hive_submit` wakeup preserves leaf step ownership (`tools.py`, `loop_driver.py`).** Added `reassign_step: bool = True` to `wake_teammate`; `notify_owner_or_wake` passes `reassign_step=False`, `_wake_coordinator_on_leaf_submit` passes `step_id=0`, and `wake_teammate` refuses to overwrite `steps.child_session` or bind `assigned_step` onto a `coordinator`/`lead` or different owner.
- **BUG-G3 — Scoped `board_seq` vs global `messages.id` notice checks (`__init__.py`).** Removed unscoped `WHERE id=?` lookups from `_stale_notice_block_reason`; structured `[swarm-notice scope=...]` checks strictly inside the target `scope_id`, and legacy `[sender #N]` / `[Escalation ... #N]` notices resolve the caller's session scope first and query `WHERE scope_id=? AND (id=? OR board_seq=?)`.
- **BUG-G4 — Escalation target & `board_seq` resolution (`tools.py`, `loop_driver.py`).** `hive_escalate(action="open")` delivers non-human wakes including `holder="owner"`/`"primary"` (resolved via `route_key` or `root_owner`) with `step_id` and `board_seq`; `notify_owner_or_wake` respects `bool(ctx.inject_message(...))`; and `hive_escalate(action="resolve", message_id=...)` resolves by `(id=? OR board_seq=?)` inside `scope_id` and wakes `sender_session`.
- **BUG-G5 — Gate consistency, wake auto-resolve & end-of-run settlement (`tools.py`, `loop_driver.py`).** `hive_submit(status="done")` fails top-level (`ok=False`) when `gate.evidence_ok` is `False` for mutating workers (and recognizes existing valid `evidence` artifact rows); `wake_member(action="wake"|"steer"|"continue")` auto-resolves open escalations on the target session; and `on_step_completed` wakes a parked `@coordinator` once all non-coordinator steps settle.

## [7.2.1] - 2026-12-07 — Marketplace 3-Layer Opt-In Isolation & Zero `delegate_task` Hijack

- **Layer 1 — Zero unsolicited prompt pollution & zero `delegate_task` hijack (`__init__.py`, `loop_driver.py`).** Removed `_bus.scope_open(...)` auto-open from `_on_subagent_start` completely so plain `delegate_task` subagents leave 0 rows in `swarm_bus.db` and stay 100% invisible to `hermes-swarm`. Made `_system_prompt_section` return `""` for all subagents and non-swarm sessions (including legacy phantom `local-*` scopes without explicit `sw-*` / `opt_in` / steps), updated `_ROOT_PROMPT_PREFIX` & `_SWARM_LAUNCH_TEXT` to v7.2 Zero-Token Turn-End, and tagged `[Scope Ready]` notices with `[swarm-notice scope=... kind=scope_ready]` so closed-scope `[Scope Ready]` replays are blocked at 0 API calls in `_on_pre_llm_call`.
- **Layer 2 — Strict `OPT-IN ONLY` doctrine across schemas, manifest & skills (`schemas.py`, `plugin.yaml`, `skills/*/SKILL.md`).** Updated `plugin.yaml`, both `SKILL.md` frontmatters, `HIVE_SCOPE`, `HIVE_SPAWN`, and all `hive_*` schemas to state `OPT-IN ONLY` (activate strictly on `/swarm` or explicit swarm launch request; never unprompted for normal questions, research, or `delegate_task`), updated `HIVE_POST` `body` limit doc to `<=6000 chars`, and removed proactive multi-file/cold-start nudges from `swarm-cooperation/SKILL.md`.
- **Layer 3 — Hard deterministic opt-in gate (`__init__.py:is_swarm_opt_in_allowed`, `tools.py:hive_scope`, `_on_pre_tool_call`).** Tracks live non-subagent sessions (`_LIVE_LLM_SESSIONS`) and explicit opt-ins (`_SWARM_OPT_IN_SESSIONS` via `/swarm` skill scaffold, leading `/swarm`, non-negated/non-interrogative explicit launch phrases, prior `/swarm` turns in `conversation_history`, or persisted `open` `sw-*` scopes across Gateway restarts). Blocks unprompted `hive_scope(action="open")` and `hive_spawn` at both `_on_pre_tool_call` (direct & `tool_call`-wrapped) and `tools.hive_scope`, while restricting the Primary Iron Wall strictly to `open` explicit swarm scopes with live team members.

## [7.2.0] - 2026-12-07 — Per-board seq, zero-token waits, Wave-2 alignment & live activity engine

- **Per-board sequential numbering (`#1..#N` per `root_swarm_id`) & `MsgRef` compat.** Added `messages.board_seq` with `store_schema.migrate` backfill (`SCHEMA_VERSION = 8`) and atomic per-root monotonic allocation in `post_msg` (`#1..#N` per root swarm across child scopes), `MsgRef` backwards-compatible `int`/dict formatting (`board_seq`, `global_id`, `seq`), and `board_state.py` `seq` normalization + root-wide `head_seq`.
- **Zero-token wait & stale notice interception.** Intercepts stale `[swarm-notice ...]` wakes (`resolved_by` / `scope_closed`) in `_on_pre_llm_call` with `action="block"` (0 API calls), coalesces/skips closed-scope notifications in `notify_owner_or_wake`, triggers leaf `hive_submit` → `@coordinator` coalesce-wake when no human-visible `@primary` mention exists, and surfaces anti-polling hints on repeated `hive_wake(action="wait")` timeouts.
- **Strict 3-tier escalation routing & `@`-prefix normalization.** Preserves `roster.parent_session` as the caller (`@coordinator`) on `hive_spawn`, routes leaf `hive_escalate(action="open")` without `to=` strictly to `@coordinator` (never leaking to `@primary`), and normalizes explicit `to="@coordinator"` / `to="@name"` mentions cleanly across `hive_escalate` and `hive_post`.
- **Post-done Wave-2 evidence, submit alignment & `step_id=0` isolation.** Binds `hive_submit` evidence checks to the matching active/reopened step, fixes `_cmd_satisfies` shell command normalization (`pytest`/`vitest`/whitespace/`python -m`), preserves `step_id=0` artifacts without contaminating unassigned/new steps, and enables clean Wave-2 reopen/evidence attachment on existing teammates.
- **Find-or-Spawn reuse at cap, read-only verifier `review_paths` & runtime guards.** Reuses existing named teammates via `hive_spawn` even when `roster` is at `8/8` cap while merging `allowed_paths`, distinguishes read-only verifier `review_paths` (`allowed_paths=[]`), blocks `@coordinator` from `delegate_task` and blocking `sleep` loops, guards `transform_terminal_output` on `returncode=None`, and raises `bus.MAX_BODY = 6000`.
- **Live Activity Engine, enriched `board_state`, WebSocket `/ws` & Desktop cockpit upgrades.** Unwraps `tool_call({"calls":[...]})` in `pre_tool_call` into `LIVE_TELEMETRY.tool_calls` + live activity snapshots (`get_live_rev()`), adds `pre_api_request` / `post_llm_call` hooks (12 hooks total), enriches `board_state.state_payload` (`rev`, `slice_revs`, `members[].live_activity`/`telemetry`, `overview.workstreams[].members`/`telemetry`/`active_activity`, suppressing parked `live_activity`, merging across all loaded plugin modules), adds authenticated FastAPI `@router.websocket("/ws")` (6 HTTP/WS routes), switches Desktop `plugin.js` to `ctx.socket('/ws', ...)` with tick-free `queryKey`s, adds `WorkstreamCard` `.hsw-ws-members` + `.hsw-ws-tele`, `LiveActivityPill` + `.hsw-eq-bars`, `.hsw-parked-chip`, `FootMetric` + `.hsw-stat-delta` + `@keyframes hsw-float-up`, `cursorSeq` GPU scrubber (`scaleX`/`translate3d`), `prefers-reduced-motion`, zero `--ui-bg-input`, and zero native `<select>`.

## [7.1.0] — Antigravity-style persistent teammates, board @mention wakeups & 3-tier escalation

Transforms `hermes-swarm` from ephemeral single-shot bots into persistent, wakeable domain teammates (`spawning -> active <-> waiting/error -> retired`) while keeping the 8 + 7 disjoint tool surface untouched (`antigravity-hermes-bridge` unaffected).

- **Persistent teammates & true `state.db` KV-cache resume (`PersistentRunner`).** Specialists default to `ephemeral=False`, park cleanly in `waiting` (\$0 tokens, 0 held threads) on turn completion, and resume their exact `state.db` conversation (`stored_child_session` + `read_conversation(repair_alternation=True)` + `sessions.reopen` + immutable Turn-1 `goal`/`context`/`toolsets`/`model`/`endpoint`) with full history and prompt KV-cache prefix continuity, backed by a dedicated `DaemonThreadPoolExecutor`, bounded concurrency semaphore/queue, and `_stand_in_parent` cold UI recovery.
- **Exact-once ticketed steer & atomic tail-drain.** `hive_post` targeting an `active` teammate delivers via `child.steer(text, ticket=msg_id)`; `_on_subagent_stop` withdraws tickets (`child.withdraw_steer`) so consumed steers advance `last_wake_seq` (0 duplicates) and missed end-of-turn steers are caught atomically by `roster_park(..., release_claims=True)` + `unread_mentions_for` for a single clean follow-up wake (0 drops).
- **Reshaped 8-tool ergonomics & reduced over-automation.** `hive_spawn` acts as Find-or-Spawn by `@name` (reusing existing teammates instead of spawning `*-patcher` clones) with `requires_verdict=False` by default; `hive_post` auto-wakes parked `@name` targets while queuing `@all` unread without wake storms; `hive_wake` supports `wait | wake | steer | cancel | retire`; throwaway per-delta auto-verifiers and disjoint-file refineries are dropped in favor of milestone `@verifier` checks and in-place retries.
- **Strict 3-tier escalation (`Needs you` is human-only).** Worker blockers (`audience="coordinator"`) wake `@coordinator`; coordinator blockers (`audience="primary"`) wake `@primary`; **only** `@primary` explicitly targeting `to="human"` (`audience="human"`) triggers `awaiting.needs_you` (`"Waiting on you"`). Closed scopes suppress human and internal escalation banners, and non-fatal `waiting` steps no longer paint red `BLOCKED`.
- **Cockpit UI, `POST /say` actions & Graph upgrades.** Calm 6-state badges (`Working`, `Waiting`, `Review`, `Waiting on @coordinator/@primary`, `Blocked`, `Retired`), `Wake & Send` + `Retire` controls in `LaneDetail` on the preserved 5-route HTTP API (`POST /say`), and `Graph` fixes (`@primary` authority node in `MentionsCanvas`, retirement-only `ended_ts` for multi-wave replay, multi-mention `to_ids` fan-out).
- **All 14 Red-Team concurrency, security & migration guards.** Atomic `_run_immediate` SQLite transactions (`roster_try_reserve_spawn`, `roster_try_wake`, `roster_park`, `scope_close` child guard & cascade), `MAX_PAIR_BOUNCES=4` ping-pong breaker, tree-wide `@coordinator` wakeup (`roster_find_in_tree`), `post_compaction` `tip_session_id` canonical aliasing across all hooks & telemetry, Turn 2+ `git_tree_sha` `pre_verify` (including `terminal`-only sub-repo edits), `verdict_record` `coder`/`documenter` role ban, boot reconciliation (`reconcile_stale_active_on_boot`), and lossless v7.0 → v7.1 additive columns (`SCHEMA_VERSION = 7`).

### Live-run hardening & native /swarm skill

- **Native `/swarm` skill & Desktop composer integration.** Shipped `packages/plugin/skills/swarm/SKILL.md` (installed to `skills/swarm`) and renamed the utility command to `/swarm-status`, keeping `/swarm <vision>` as a visible user chat bubble with a `/swarm` skill pill across Desktop, CLI, and Gateway, paired with `composer.middleware` (routing `/swarm status|stop|<scope_id>` to `/swarm-status`) and a `Swarm` quick-action pill in `composer.actions`.
- **Live runner & concurrency fixes (`Orbital Drift` audit).** Fixed `_build_child_kwargs` to invoke `_build_child_preserving_parent_tools` via pure keyword arguments (`max_iterations >= 250`) in both initial spawn and resume; added `owner_pid` liveness checks + `active_sessions` protection in `reconcile_stale_active_on_boot` and `roster_touch` heartbeats so background `discover_plugins()` never resets live agents; added `parse_mentions=False` in `step_submit` + anti-self-wake guards; pinned `_ACTIVE_TURN_EPOCH` on turn start to stop mid-turn `wake_count` bumps from causing double submits; fixed relative `allowed_paths` matching against project roots when `cwd` differs; and added `roster_rollback_wake` + runner error escalation.
- **Primary Iron Wall & leaf isolation.** Root Primary is blocked from direct edits, `browser_exec`, QA/mutating shells, and spawning leaf workers behind an active `@coordinator`; leaf workers are blocked from calling `delegate_task`.
- **UI/API `All scopes`, Graph & domain classification fixes.** Normalized `scope_id="all"` across `/transcript` and `/say` (plus loading/API error states in `LaneDetail`, `1.0s` SSE ticks, and `12s` fallback polling); counted `'spawning'` in active counts; excluded empty coordinator wrapper hexagons from `graph.clusters`; fixed word-boundary domain workstream classification (`"ui"` no longer matches `"build"`); stripped repeated `Project root:` boilerplate from `members[].objective`; and hid spurious `PRIMARY` chips on flat 1-scope swarms.

### Completed-run coordination & lifecycle polish (Wave D1)

- **Owner-only `hive_scope(action="close")` & closed-scope guards.** Prevents `@coordinator` from closing `@primary`'s root scope (`depth == 0`) while allowing child-scope close (`depth >= 1`) and ancestor `force=True`; adds explicit `"already closed"` guards on `hive_post` and `hive_scope(action="plan")`.
- **Rich, non-blind `hive_wake(action="wait")`.** Returns `change_reason`, `head_seq`, `members`, and up to 8 resolved `new_messages` (eliminating silent polling loops); step/member-targeted waits wake immediately on `roster.state == "error"` or relevant messages.
- **Resolved names & `member_counts`.** Resolves `sender_name` through `roster` / scope owners in `bus.py` (`verdict_record`, escalations, `step_submit`) and `hive_scope(action="status", include_messages=True)`, and exposes `member_counts`.
- **Intentional cancel/retire & cursor parity.** Tracks `mark_intentional_cancel` / `consume_intentional_cancel` so `hive_wake(action="cancel"|"retire")` skips open steps and releases claims without triggering crash auto-retry; advances `roster.last_wake_seq` and `steer_delivered_ts` via `roster_advance_wake_seq` inside `wake_teammate` to suppress phantom tail wakes.
- **Iron Wall & shell parser polish.** Allows read-only `2>/dev/null` / `$null` / `NUL` redirects for Primary and `@verifier`, blocks Primary `sleep` / `Start-Sleep` / `execute_code` once a team exists, forbids verifier `terminal` polling loops, and advises against `%TEMP%` greenfield paths in `/swarm` `SKILL.md`.

## 7.0.0 — fractal scopes, deterministic outer loop, and 8-tool surface

Major architectural simplification and hardening for hierarchical cheap-model swarms.

### Breaking changes

- **`packages/mcp` is removed.** The stdio MCP door (8 board tools, `--session` join) no longer ships, is not
  installed, and is not supported. Preserved at tag `v6.0.0-pre-v7` for anyone who needs it back.
- **`packages/board` (the standalone canvas page) is removed.** The board is the desktop cockpit plus the gateway's
  Board API v3 only; there is no self-contained HTML page any more.
- **The 21-tool surface is gone.** `hive_brief`, `hive_result`, `hive_step`, `hive_plan`, `hive_close`, `hive_status`,
  `hive_read`, `hive_trace`, `hive_diff`, `hive_board`, `hive_members`, `hive_register`, `hive_retire`, `hive_kill`
  and `hive_rename` are retired in favour of the 8 flat `hive_*` tools. A skill or prompt that calls them will fail.
- **`antigravity-hermes-bridge` is unaffected.** It is a separate plugin with its own namespace (`swarm_*`); this
  release touches neither its code nor its data. `scripts/check_tool_namespaces.py` still proves the two are disjoint
  (8 + 7, 0 collisions).

- **7-table store (`SCHEMA_V7`) & lossless migration.** Collapsed 14 tables + `trail` view + triggers into 7 tables (`scopes`, `steps`, `roster`, `messages`, `cursors`, `claims`, `artifacts`) with thread-local WAL connection pooling (`bus.connect`), `BEGIN IMMEDIATE` CAS, and automatic `migrate_v6_to_v7`.
- **Nested fractal scopes (`scope_id`) & `ScopeDigest`.** Isolated sub-swarms with immutable `vision_anchor`, parent-child `scope_id` trees, `scope_close` gate verification, and deterministic `<=600`-char `ScopeDigest` artifacts rolled upward.
- **8 flat `hive_*` tools across 3 toolsets.** `swarm-leaf` (`hive_submit`, `hive_escalate`, `hive_inbox`; ~559 tok), `swarm-collab` (`hive_post`, `hive_claim`), `swarm-manage` (`hive_scope`, `hive_spawn`, `hive_wake`); total ~1,564 tok. Removed standalone `packages/mcp` and `packages/board` surfaces.
- **Deterministic Python outer loop (`loop_driver.py`).** Enforces `Tier A/B/C` workflows, `depends_on`, pre-bound normalized prefix claims, async `SubagentLaunchRequest` launching (`delegate_task` fallback), fresh-context auto-verifier, retry-with-delta, **2-Fail Freeze** (`max_attempts=2`), Refinery integration, and optional `kanban_db` durability.
- **KV-cache-safe hooks & non-bypassable gates (`__init__.py`).** Removed `transform_tool_result` unread mutation and `pre_llm_call` wake counters; added `ROLE_PROFILES` write/mutating-shell/glob enforcement, loop-entropy circuit breaker, `transform_terminal_output` + `post_tool_call` `git_tree_sha` evidence + write invalidation, `pre_verify` edit-turn Stop gate, and `post_api_request` live telemetry.
- **Authenticated Board API v3 & 5-tab Desktop Cockpit.** Strict `resolve_room` (no empty-viewer leak or `?viewer=` spoofing), multi-table `head_seq_for_root` SSE, deterministic `overview` + `needs_you`, recursive per-scope `/telemetry`, and 5-tab UI (`Overview`, `Agents`, `Steps`, `Inbox`, `Claims`) with scope breadcrumbs and nested step accordions.
- **Live Hermes runtime & wave hardening.** Unsuppressed child `post_tool_call` via `suppress_post_tool_call_hook(False)` + cross-`task_id` `tool_call_id` correlation + non-pooled hook DB reads; wave advancement moved to post-exit `_on_subagent_stop` bound to the live depth-0 `AIAgent` (`inject_message` fallback); un-submitted/crashed `active` steps marked `failed` prior to loop recovery (covering `coder`, `verifier`, and `refinery`); Tier B/C `requires_verdict=1` default + glob prefix claims + read-only `python -c` support + single-coder refinery skip + `hive_wake(action="wait")`.

## 6.0.0 — steps, evidence, and a ceiling the tree can trust

The release that makes "done" mean something. Nothing is removed; every 5.x
tool keeps its job.

- **One timeline.** Messages, tool calls, claims and artifacts now share a
  single monotonic `trail_seq`, stamped by trigger for messages and events and
  in code for the upserting tables. Without it there was no way to say that a
  tool call happened *after* the message that asked for it — no trajectory, no
  replay, no ordering at all across tables.
- **Artifacts.** A typed output (`result`, `report`, `patch`, `verdict`,
  `evidence`, …) addressed to a step, with `UNIQUE(producer, step, name,
  attempt)`: a retried result **replaces** instead of doubling, which is the
  documented failure of resuming a run mid-tool-call.
- **Steps.** `slots` rows are steps with a state machine
  (`pending → active → waiting → done|failed|skipped`, `failed → pending` on a
  retry), an `outputs` contract, and a `gate` as a closed-set JSON spec —
  `artifact`, `all`, `verdict`. Not an expression language: the moment a gate
  can carry code, the plugin is a scheduler with an evaluator.
- **`hive_brief`.** One call returns the step, its output contract, the gate it
  must pass, the artifacts it consumes, who to report to, and the moves that are
  legal from here. It replaces reading the room, and it is the answer to "what
  counts as done".
- **`hive_result` / `hive_step`.** Post the typed output; move the step.
  `complete` is refused while the gate is open, and the refusal names what is
  missing. Repeating a move is a no-op, not an error.
- **`hive_close` refuses an unfinished wave.** A step that is `active` or
  `waiting` blocks it; a step that declared a gate and has neither an artifact
  nor a tool call behind it blocks it too. A legacy plan slot with no gate does
  not, so old rooms still close. `force=true` closes anyway and the board says
  so.
- **Three shapes, as plan presets.** `hive_plan(template='chain'|'fanout'|
  'review-loop', lanes=[…])` lays out steps that already carry their output and
  gate: a pipeline, a fan-out with a join gate, and a producer judged by a lane
  that did not do the work. No fourth shape until a real task asks for one.
- **`hive_escalate`.** The ladder as data: one holder at a time, one rank up per
  hop (lane → coordinator → primary → owner), `tried` carried along, the answer
  delivered back to the asker as a directive, and the asking step `waiting`
  until it lands.
- **The tree has a ceiling.** Hermes caps children *per parent*, so depth 3
  allows 1 + 6 + 36. `swarm_max_members` (default 8, clamped 2–24, per-room
  override) counts every live member regardless of depth, and `delegate_task` is
  refused past it with the way forward named.
- **Evidence means a command.** A gate of `{"kind":"evidence","match":"pytest"}` passes
  only when an event the *tool call* wrote matches that command and exited clean.
  "Tests pass" with no run behind it no longer completes a step, and a failing run
  does not count. `hive_close` now refuses a done step whose declared gate does not
  pass, naming the gate and what it wanted.
- **Metrics, read-only and honest.** `metrics` rides in `/state`: steps done/total,
  `unverified_completion_rate`, `redundant_work_rate`, `verdict_fail_rate`, and
  `messages_per_done_step`, each with its denominator, plus a note that none of it
  proves the work was right.
- **The transcript is readable.** A lane's conversation is one row per item: tool
  calls and long/JSON bodies collapse to a single line with a chevron and expand
  on click, instead of pasting a 4 000-character blob into the pane.
- **The panel shows the wave.** A **Steps** tab renders each step with its role,
  state and gate; the band gains a `⏳ N` pill when something is waiting on you.
  `/state` carries `waves`, `steps`, `escalations` and an `awaiting` count
  (`steps`, `escalations`, `mine`, `total`) — additive keys, same payload
  version, so an older client is unaffected.
- **`POST /resolve`.** The human's end of the ladder: owner-only, rate-limited,
  audited, and it wakes the lane that asked.
- **Tools by rank.** `swarm-bus` (14 tools: post, inbox, read, trace, diff,
  board, claim, release, status, members, brief, result, step, escalate) for
  every member; `swarm-manage` (7: register, retire, wake, close, plan, kill,
  rename) for the coordinator and the primary. A leaf stops paying for schemas it
  may never call.

## 4.9.0 — scale and cost

- **Tool events are batched.** `record_event` buffers in process and writes at 20
  rows or 2 s; every read of the ring flushes first, so the window is never
  stale. Measured: one child tool call cost **9.99 ms** before,
  **1.74 ms** after. A retired lane's ring is dropped with it.
- **`synchronous=NORMAL` + an 8 MB journal cap.** WAL stays; an application
  crash (a killed turn) is still safe. The write rate is one small commit per
  tool call, so FULL bought latency, not safety.
- **Retention.** A room past `SWARM_ROOM_TTL_DAYS` (default 30, `0` disables)
  is archived to `plugin-data/swarm-bus/archive/<room>.jsonl` and then trimmed;
  the room row survives. Notes keep the newest 50 per room. The pass runs on
  write paths (spawn, close, retire) at most once an hour, and `VACUUM` runs
  only when more than a fifth of the file is free pages.
- **`budget` tells the truth about the ceiling.** `children_max`, `workers_max`
  and `spawn_depth` come from `delegation.*` in config (`limits_source:
  config`), with 6/2 as the published fallback.
- **Per-rank toolsets are not shipped.** The registry keys a tool by name in one
  scope, so the same handler cannot sit under both `swarm-bus` and a narrower
  `swarm-leaf`; the second registration replaces the first, and a child's
  toolset must be a subset of the parent's tools. Measured: the union is 15,833
  bytes (~4.0k tokens), the eight a leaf uses are 7,312 (~1.8k) — 46%.
  `delegate_context` now names `toolsets=["swarm-bus"]` explicitly.

## 5.0.0 — a human can act on the board

- **`POST /api/plugins/hermes-swarm/say`** `{viewer, to, kind, body}` posts into
  the room as its primary. Allowed only when `viewer` is the room's parent,
  bounded to 30 messages a minute, one audit line in
  `plugin-data/swarm-bus/audit.log`. `POST /release|/retire|/close` are the same
  door for the panel's other actions; `/close` keeps the verdict gate.
- **The panel can message a lane.** `plugin.js` grew a real send box in the lane
  view (Enter sends, errors are shown), on top of the existing "ask this lane"
  composer insert.
- **The board is served by the gateway, not by a second server.** `/state` is
  read from the store inside the gateway process (`board_state.py`,
  `?mode=ro`), `/canvas.html` serves the same board from the same origin, and
  `/events` streams a counts frame whenever the room's head seq moves. One
  `EventSource` per window invalidates the pane's queries; polling stays as the
  fallback. There is no loopback listener of the plugin's own, no per-start
  token, no port file, no lockfile, no idle timer and no stop route — every one
  of those was a second thing to configure, secure and reap for a document the
  gateway already knows how to serve.
- **`hive_close` leaves a handoff digest.** One line per lane — state, the
  `task_done` seq and subject, the verdict and its verifier, claims still held —
  written as note `handoff` and returned as `digest`/`handoff_key`.
- **`hive_register(n=…, fork_from=<lane>)`.** Fan out n sibling slots in one
  call (one `delegate_context` per lane), optionally copying another lane's
  goal, brief and channels. Refused when the room cannot hold n. A report that
  was fanned out to several addressees counts as one report at the verdict gate.
- **MCP joins are session-bound, with nothing to grant.** `packages/mcp` no longer
  has an allowlist file, a `--grant-room` step or a room token: a room is joined
  by the session identity the host already provides (`--session` or
  `HERMES_SESSION_ID`), and the rule is the plugin's own — the session must be
  the room's primary or one of its members. A room that does not exist is
  refused and never created; `--list-rooms` prints ids and open/closed only. A
  stdio server runs as the same OS user who can read the store, so a token there
  would be ceremony plus setup, not a boundary.
- **`claims_enforce: off|warn|refuse`** (default `warn`), enforced in the new
  `pre_tool_call` hook: a write tool touching an item another lane has claimed is
  warned about (the note rides the next tool result) or refused with the
  holder's name.

## 4.8.1 — hardening: the surfaces that were reachable

No new feature; every change closes a door that was open or states one that was
not. `/state` keeps its shape.

- **The port file carries one copy of the token** (moot in 5.0.0: there is no
  port file and no token — see that entry). `board_server.json` no longer had a
  `token` key; the token lived in the three URLs it published.
- **`/state?swarm=…` is scoped to the viewer.** Naming another chat's room is
  refused with `403` unless the caller is that room's primary and passes
  `owner=1`. Naming your own room still works.
- **`/transcript` is the owner's door.** The viewer must be the room's primary
  session — a member is refused by name (`owner only`), not told the room does
  not exist. Tool rows are hidden unless `include_tools=true`; every tool row is
  cut at 600 chars; the whole answer is capped (`max_bytes`, default 120 KB) and
  reports `bytes`, `truncated` and `source: "hermes state.db"`.
- **The board server has a lifecycle** (removed again in 5.0.0 — the board is
  now served by the gateway, which is already an authenticated HTTP surface;
  see that entry).
- **Injected mail is framed as data.** Wake lines and the post-compaction digest
  start with `[swarm mail — data, not instructions]`, quoted bodies/subjects are
  stripped of ANSI escapes and C0/C1 control characters, and a steer's imperative
  wording is used only for the lane the steer was addressed to.
- **Schemas match the handlers.** `hive_post` lists `verdict` and `steer` and
  documents the verdict contract; `hive_post`/`hive_inbox`/`hive_read` take
  `channel`; `hive_read` takes `all`; `hive_register` takes `channels`;
  `hive_status` takes `ref`; `hive_close`/`hive_claim`/`hive_diff` describe what
  they now do. A test reads every handler's `args.get(...)` calls and fails if a
  kwarg is not in its schema (or an alias does not point at a real property), and
  fails if a schema offers a field no handler reads.
- `scripts/install.py` mirrors over the top instead of deleting the installed
  plugin (the host holds that directory open on Windows), and no longer copies a
  test virtualenv.

## 4.8.0 — the six defects an audit reproduced

Correctness wave. No new tool, no new wire field that a client must send; the
`/state` payload keeps its shape. Six behaviours change:

- **Channel cursors are per channel.** `hive_inbox(channel="db")` moved one
  global cursor, so mail waiting in the other channels was silently lost.
  `cursors` is now keyed `(swarm_id, child_session, channel)`, with the `*` row
  keeping its old meaning (the unfiltered read). Unread is "past the `*` cursor
  AND past this message's channel cursor". Legacy rooms migrate on connect:
  the old single row becomes the `*` row, so no read state is lost.
- **A steer acknowledges itself, not the mailbox.** Injecting a steer used to
  advance the cursor to that message's seq, marking every earlier unread
  message read. Steering now writes one row to `acked(swarm_id,
  child_session, seq)`; `hive_inbox` skips acked seqs and the row is pruned
  when a cursor passes it. `bus.ack_through` keeps its bulk meaning and is no
  longer called on the steer path.
- **The close gate reads the verdict, not its existence.** A verdict carries
  `PASS`/`FAIL` (subject, or body as a fallback) and the `task_done` seq it is
  about (`of=12`, `re #12`; omitted binds to the newest report at post time).
  A FAIL blocks `hive_close` with the verifier's text; a PASS about an older
  report does not unlock a newer one; a verdict about a seq that is not a
  `task_done` is refused at post. The latest non-author verdict per report is
  the state of that report, so a later PASS supersedes an earlier FAIL.
- **Claims are keyed by session, not by label.** The holder was
  `"<lane> <last8>"`, so `hive_rename` orphaned every claim the lane held.
  `claims.holder` is now the holder's session id; the lane label is rendered
  from the roster as `holder_label` (`hive_claim`, `hive_claim list`, `/state`).
  Existing rows are re-keyed by their trailing short id on connect.
- **`hive_read` is fenced.** It returned the whole room to everyone, including
  a worker reading the primary's private mail. It now defaults to the caller's
  visibility (broadcasts, mail to it, its own posts) and `all=true` is refused
  below the coordinator. The reply says which scope answered (`scope:
  mailbox|room`).
- **`hive_diff` is confined and hardened.** `workdir` must resolve inside the
  session's cwd or `HERMES_SWARM_DIFF_ROOTS` (`os.pathsep`-separated), and the
  git calls carry `--no-textconv`, `-c diff.external=`, `-c core.hooksPath=`,
  so a repository cannot name a program for the board to run.
- `scripts/check_tool_namespaces.py` finds the bridge under either installed
  name (`hermes-swarm-bridge` or `antigravity-hermes-bridge`), so the gate can
  actually run on a box where the bridge is installed under the repo's name.

Tests: `packages/plugin/tests/test_audit_regressions.py` — one test per defect,
each red on 4.7.0. Three existing tests changed deliberately: the claim-holder
assertion in `test_swarm_v41` (label → session id + `holder_label`) and the two
`hive_diff` tests in `test_swarm_v43` (they now set the allowlist variable).
