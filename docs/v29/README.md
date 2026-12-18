# v29 — proportional excellence: release preparation

> **Status: release-prepped `0.29.0` on branch `release/0.29.0` (base `e0b8a36` on
> `v28-master`); Wave 29.6 benchmark and release evidence are pending integrator.**
> The latest tagged release remains `v0.28.0` (release commit R1 `405e468`, GitHub Release
> published). All version carriers in this tree read `0.29.0`; the annotated tag `v0.29.0`,
> tagged CI receipt, GitHub Release and catalog-submission pin are prepared here as
> placeholders and are completed by the integrator after Wave 29.6. Waves `29.0`–`29.5` are
> landed and recorded in [`IMPLEMENTATION-LOG.md`](IMPLEMENTATION-LOG.md); Wave 29.6's
> benchmark results are not written in this release-prep pass.

**Source plan:** [`V29-PROPORTIONAL-EXCELLENCE-PLAN.md`](V29-PROPORTIONAL-EXCELLENCE-PLAN.md) —
Primary-led proportional orchestration, zero-ceremony execution, obligation-falsifying
verification, live `v0.28` hook completion and anti-overfitting multi-domain generalization
(`Wave 29.0` through `Wave 29.6`). **Benchmark protocol:**
[`GENERALIZATION-BENCHMARK-PROTOCOL.md`](GENERALIZATION-BENCHMARK-PROTOCOL.md) — pre-registered
paired blind-judged protocol across four orthogonal archetypes; instrument validation is
recorded in its Appendix A.

**Horizon and gate:** [`docs/ROADMAP.md`](../ROADMAP.md) carries the v29 row, the standing
constraints and the prior release history.

---

## The sequential rule

**No wave starts until the previous wave's landing commit has its own pushed green CI run.**
One wave per landing commit, never two waves in one unverified commit, and never a wave row
advanced on local tests alone. The order is fixed:

`29.0 → 29.1 → 29.2 → 29.3 → 29.4 → 29.5 → 29.6`

## Hard invariants

These hold for the whole v29 line and are restated in the plan and in
[`docs/ROADMAP.md`](../ROADMAP.md#standing-constraints-apply-to-every-horizon).

| Invariant | What it means | Oracle |
|---|---|---|
| **Exactly nine public tools** | `hive_scope`, `hive_spawn`, `hive_post`, `hive_inbox`, `hive_memory`, `hive_artifact`, `hive_task`, `hive_review`, `hive_submit` remain the only registered tools. New capability is an `action` enum, a gateway route or a `/swarm <subcommand>`. | `python scripts/check_tool_namespaces.py --ours packages/plugin/plugin.yaml` |
| **100% plugin-only** | Zero core edits, zero import/coupling to `antigravity-hermes-bridge`, zero runtime monkeypatching. | `git ls-files`; import/patch scan |
| **Additive persistence only** | `SCHEMA_VERSION` stays `12` and `LINEAGE_SCHEMA_VERSION` stays `2` for v29; Board API stays `"v": 3` and only gains keys. No v29 wave changes `store_schema.py` DDL. | `python scripts/verify_doc_truth.py`; `store_schema.py` |
| **Domain-general mechanisms only** | Routing, prompts and verification are Primary-led and operate on explicit source obligations; no heuristic is tuned to `LedgerLoop` or `TaskFlow`, and held-out tasks are never referenced during v29 development. | Plan §0 anti-overfitting laws; protocol §0 |
| **Verification independence** | Author ≠ judge, owner ≠ judge, read-only judges in detached worktrees, human-only `needs_you`, `?mode=ro` read routes, close as a gate. | `pytest packages/plugin/tests -q` |
| **Fail-safe handlers** | Every tool handler returns JSON (`{"ok": false, "error": "…"}` on failure); hooks never raise and are no-ops without a swarm. | Tool-schema and hook contract tests |
| **Sequential CI truth** | Each wave commit is pushed and measured on its own SHA; the run id and test command are recorded in the implementation log. | [`IMPLEMENTATION-LOG.md`](IMPLEMENTATION-LOG.md) |

## Wave sequence

Statuses are the honest value for this tree. Waves `29.0`–`29.5` are `done` with their own
pushed green CI runs recorded in [`IMPLEMENTATION-LOG.md`](IMPLEMENTATION-LOG.md); Wave `29.6`
is benchmark/release prep in flight, with results, tag, CI receipt and GitHub Release pending
integrator sign-off. The theme is a pointer; the binding scope, exit gate and pod dispatch
for each wave are in [the plan](V29-PROPORTIONAL-EXCELLENCE-PLAN.md).

| Wave | Theme | Status |
|---|---|---|
| **29.0** | Per-seat cost, token and latency forensics profiler (`/swarm telemetry`, Cockpit HUD) | `done` — merge `ee41d2b` + `41c0cda` + `bb3eacb`, CI run `50202550332` at `bb3eacb`, 8/8 green |
| **29.1** | Deterministic Python baton engine and live-runner stall elimination | `done` — `f5fa05e` + `c02192f`, CI run `50217501502` at `c02192f`, 8/8 green |
| **29.2** | Silent Craftsman workers: push-only leaf context, one-shot submit and turn-end auto-harvest | `done` — `241a369` + `20c7b1d` + `d26b109` + `28b3d69` + `6369f9c`, CI run `50241494262` at `6369f9c`, 8/8 green |
| **29.3** | Primary-led cognitive topology dispatch, verbatim source pinning and promotion safety net | `done` — `379102f` + merge `c633f95` + `ca1afed` + `68b8cb3`, CI run `50269433147` at `68b8cb3`, 8/8 green |
| **29.4** | Source-obligation adversarial verifier and architectural cohesion finisher | `done` — `debf66c` + merge `a3838f3` + `49f9c48`, CI run `50275786784` at `49f9c48`, 8/8 green |
| **29.5** | Deferred `v0.28` live hook wiring, documentation refresh and marketplace row 30 (35/36) | `done` — `6410dee` + merge `07fb5b6` + `fd78f1f` + `3bd1258`, CI run `50286930485` at `3bd1258`, 8/8 green |
| **29.6** | Anti-overfitting four-archetype generalization benchmark and `0.29.0` release | release prep landed (`0.29.0` lockstep, protocol Appendix A validated instruments, catalog placeholder); benchmark results, annotated tag, tagged CI receipt and GitHub Release pending integrator |

Recorded: waves `29.0`–`29.5` are logged in [`IMPLEMENTATION-LOG.md`](IMPLEMENTATION-LOG.md) with
their commits, CI runs and test commands. The version carriers read `0.29.0`; `SCHEMA_VERSION`
stays `12`, `LINEAGE_SCHEMA_VERSION` stays `2`, Board API stays `"v": 3`, and the desktop
bundle builds from `32` modules. The marketplace checklist is **35/36 PASS** — only row 33
(upstream catalog PR / published marketplace listing) remains `UNVERIFIED`. The plan's
eight-item sign-off checklist is completed by the integrator alongside the Wave 29.6
results and tag evidence.

## Read order

1. [`docs/ROADMAP.md`](../ROADMAP.md) — the v29 horizon row and the standing constraints.
2. [`V29-PROPORTIONAL-EXCELLENCE-PLAN.md`](V29-PROPORTIONAL-EXCELLENCE-PLAN.md) §0 — the
   orchestration protocol, wave blueprints and anti-overfitting laws.
3. [`GENERALIZATION-BENCHMARK-PROTOCOL.md`](GENERALIZATION-BENCHMARK-PROTOCOL.md) — the
   pre-registered four-archetype benchmark, validated instruments and harness deviation note.
4. [`IMPLEMENTATION-LOG.md`](IMPLEMENTATION-LOG.md) — the per-wave evidence rows.

## Not in v29

- A tenth public tool, any host-core edit, any dependency on `antigravity-hermes-bridge`, or any
  monkeypatched core callable.
- A Board API version bump or a non-additive schema change; `SCHEMA_VERSION` moves only with real DDL.
- Task-specific heuristics tuned to a benchmark task; every mechanism must be primary-led and
  domain-general across all four archetypes.
- Benchmark results or release evidence written before the runs and integrator sign-off exist.
