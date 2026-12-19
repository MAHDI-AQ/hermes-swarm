# v29 — proportional excellence: release `0.29.0`

> **Status: `0.29.0` RELEASED** at release commit **R1** on `v28-master` (the merge of
> `release/0.29.0` `17d2173`, which carries the `0.29.0` version lockstep, into `v28-master`
> over base `e0b8a36`), tagged annotated **`v0.29.0`**, with a published non-draft GitHub
> Release. R2 is the post-tag catalog-SHA/receipt commit. **Waves `29.0`–`29.5` are `done`**
> with their own pushed 8/8 green CI runs recorded in
> [`IMPLEMENTATION-LOG.md`](IMPLEMENTATION-LOG.md). **Wave `29.6` benchmark is WAIVED (not
> passed):** the five instruments were frozen and validated and attempts were executed, but no
> valid paired Arm A / Arm B evidence exists (see
> [`GENERALIZATION-BENCHMARK-RESULTS.md`](GENERALIZATION-BENCHMARK-RESULTS.md)). The release
> ships with that disclosed gap and makes **no benchmark-result claim**. The previous release
> is `v0.28.0` (R1 `405e468`, GitHub Release published).
>
> **Post-release benchmark update (2026-12-19):** the repaired v1.1 harness produced **two
> valid paired runs** (`FUZZYAPP` and held-out `SPECPIPE-HO`); the remaining instruments were
> time-stopped after two pairs. Wave 29.6 therefore remains **INCOMPLETE / NOT PASSED (not
> waived)**. Details: [`GENERALIZATION-BENCHMARK-RESULTS.md`](GENERALIZATION-BENCHMARK-RESULTS.md)
> and [`docs/consultation/11-v29-benchmark-execution.md`](../consultation/11-v29-benchmark-execution.md).
> The `v0.29.0` release itself is unchanged; no new tag or release was created.

**Source plan:** [`V29-PROPORTIONAL-EXCELLENCE-PLAN.md`](V29-PROPORTIONAL-EXCELLENCE-PLAN.md) —
Primary-led proportional orchestration, zero-ceremony execution, obligation-falsifying
verification, live `v0.28` hook completion and anti-overfitting multi-domain generalization
(`Wave 29.0` through `Wave 29.6`). **Benchmark protocol & results:**
[`GENERALIZATION-BENCHMARK-PROTOCOL.md`](GENERALIZATION-BENCHMARK-PROTOCOL.md) (pre-registered;
Appendix A validated instruments) and
[`GENERALIZATION-BENCHMARK-RESULTS.md`](GENERALIZATION-BENCHMARK-RESULTS.md) (all attempts,
invalidity reasons, harness bugs, verdict). **Completion report:**
[`COMPLETION-REPORT.md`](COMPLETION-REPORT.md). **Combined consultation report:**
[`../consultation/10-v29-full-report.md`](../consultation/10-v29-full-report.md) (completion
report + benchmark results; links the prior v28 full report for Experiments 1–2).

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
delivered the release artifact and had its benchmark **WAIVED (not passed)** — no valid paired
evidence. The theme is a pointer; the binding scope, exit gate and pod dispatch for each wave
are in [the plan](V29-PROPORTIONAL-EXCELLENCE-PLAN.md).

| Wave | Theme | Status |
|---|---|---|
| **29.0** | Per-seat cost, token and latency forensics profiler (`/swarm telemetry`, Cockpit HUD) | `done` — merge `ee41d2b` + `41c0cda` + `bb3eacb`, CI run `50202550332` at `bb3eacb`, 8/8 green |
| **29.1** | Deterministic Python baton engine and live-runner stall elimination | `done` — `f5fa05e` + `c02192f`, CI run `50217501502` at `c02192f`, 8/8 green |
| **29.2** | Silent Craftsman workers: push-only leaf context, one-shot submit and turn-end auto-harvest | `done` — `241a369` + `20c7b1d` + `d26b109` + `28b3d69` + `6369f9c`, CI run `50241494262` at `6369f9c`, 8/8 green |
| **29.3** | Primary-led cognitive topology dispatch, verbatim source pinning and promotion safety net | `done` — `379102f` + merge `c633f95` + `ca1afed` + `68b8cb3`, CI run `50269433147` at `68b8cb3`, 8/8 green |
| **29.4** | Source-obligation adversarial verifier and architectural cohesion finisher | `done` — `debf66c` + merge `a3838f3` + `49f9c48`, CI run `50275786784` at `49f9c48`, 8/8 green |
| **29.5** | Deferred `v0.28` live hook wiring, documentation refresh and marketplace row 30 (35/36) | `done` — `6410dee` + merge `07fb5b6` + `fd78f1f` + `3bd1258`, CI run `50286930485` at `3bd1258`, 8/8 green |
| **29.6** | Anti-overfitting four-archetype generalization benchmark and `0.29.0` release | **release artifact prepared and `0.29.0` released; benchmark WAIVED (not passed)** — protocol/validated instruments, `0.29.0` lockstep, catalog pin at R2; no valid paired evidence, no judge, H1–H4 not confirmed (`GENERALIZATION-BENCHMARK-RESULTS.md`) |

Recorded: waves `29.0`–`29.5` are logged in [`IMPLEMENTATION-LOG.md`](IMPLEMENTATION-LOG.md) with
their commits, CI runs and test commands. The version carriers read `0.29.0`; `SCHEMA_VERSION`
stays `12`, `LINEAGE_SCHEMA_VERSION` stays `2`, Board API stays `"v": 3`, and the desktop
bundle builds from `32` modules. The marketplace checklist is **35/36 PASS** — only row 33
(upstream catalog PR / published marketplace listing) remains `UNVERIFIED`. The plan's
eight-item sign-off checklist marks items 1–6 met, **item 7 explicitly WAIVED (not passed)**, and
item 8 met for the release artifact with the external catalog PR tracked as marketplace residual.

## Release evidence

- **Release commit R1:** `6cb41cf2f1356a521be162d6aea03ab3675157d8` on `v28-master`.
- **Annotated tag `v0.29.0`:** tag object `8cb55d67ddf2c8658a0857dfc2d1c1994d9af701`, peeled
  commit `6cb41cf2f1356a521be162d6aea03ab3675157d8`.
- **R1 push CI:** run [`50415780589`](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/50415780589)
  — 8/8 jobs green (Ubuntu 3.11/3.13/3.14, macOS 3.11, Windows 3.11, desktop browser, host
  doctor, docs consistency).
- **GitHub Release `v0.29.0`:** <https://github.com/MAHDI-AQ/hermes-swarm/releases/tag/v0.29.0>
  — published, `isDraft: false`, `isPrerelease: false`.
- **Catalog pin (R2):** `docs/v29/plugin-catalog-entry.yaml` `sha` =
  `6cb41cf2f1356a521be162d6aea03ab3675157d8` (R1 full 40-hex, placeholder removed).
- Full receipt: [`COMPLETION-REPORT.md`](COMPLETION-REPORT.md) §11 and the CHANGELOG [0.29.0]
  entry. No benchmark result is claimed for Wave 29.6; see
  [`GENERALIZATION-BENCHMARK-RESULTS.md`](GENERALIZATION-BENCHMARK-RESULTS.md).

## Read order

1. [`docs/ROADMAP.md`](../ROADMAP.md) — the v29 horizon row and the standing constraints.
2. [`V29-PROPORTIONAL-EXCELLENCE-PLAN.md`](V29-PROPORTIONAL-EXCELLENCE-PLAN.md) §0 — the
   orchestration protocol, wave blueprints, anti-overfitting laws and sign-off checklist.
3. [`GENERALIZATION-BENCHMARK-PROTOCOL.md`](GENERALIZATION-BENCHMARK-PROTOCOL.md) — the
   pre-registered four-archetype benchmark, validated instruments and harness deviation note.
4. [`GENERALIZATION-BENCHMARK-RESULTS.md`](GENERALIZATION-BENCHMARK-RESULTS.md) — all attempts,
   invalidity reasons, harness/validator bugs and the waived verdict.
5. [`IMPLEMENTATION-LOG.md`](IMPLEMENTATION-LOG.md) — the per-wave evidence rows.
6. [`COMPLETION-REPORT.md`](COMPLETION-REPORT.md) — the full completion report and release receipt.

## Not in v29

- A tenth public tool, any host-core edit, any dependency on `antigravity-hermes-bridge`, or any
  monkeypatched core callable.
- A Board API version bump or a non-additive schema change; `SCHEMA_VERSION` moves only with real DDL.
- Task-specific heuristics tuned to a benchmark task; every mechanism must be primary-led and
  domain-general across all four archetypes.
- A passed Wave 29.6 benchmark claim, or any benchmark win/parity/loss claim: the benchmark is
  waived (not passed) and no valid paired evidence exists.
