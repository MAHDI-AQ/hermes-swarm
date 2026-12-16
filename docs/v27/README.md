# v27 — engine perfection

> **Status: released — annotated tag `v27.0.0` at `5aad76d`.** All five waves are recorded in
> [`IMPLEMENTATION-LOG.md`](IMPLEMENTATION-LOG.md) with the command that produced each claim. Wave 1 is
> `done` — CI run
> [49091393606](https://github.com/MAHDI-AQ/hermes-swarm-native/actions/runs/49091393606) at `2f502a2`,
> 5/5 jobs green. Wave 2 is `done` in three segments: **2A** (`VER-01`, `VER-02`, `VER-06`, `CTX-09`),
> **2B** (`VER-03`, `PROJ-08`, `MOD-10`) and **2C** (`CTX-08`, `TOPO-05`, `VER-05`, `VER-07`–`VER-10`,
> `PROJ-06`, `SILENT-03` — blind review, strict quorum/veto, profile verification modes, structured
> retries, the `needs_info` loop, executable `DomainPack` oracles and headless visual QA). CI run
> [49100718766](https://github.com/MAHDI-AQ/hermes-swarm-native/actions/runs/49100718766) is green (5/5
> jobs) for 2A/2B; the 2C commit is verified by the full local suite and has no CI run of its own.
> Wave 3 is `done` in segments **3.1–3.4** (wake inbox, cold-chat diet, tool universality, topologies,
> project shapes, workflows, packet/model resilience); CI run
> [49137394440](https://github.com/MAHDI-AQ/hermes-swarm-native/actions/runs/49137394440) is green (5/5
> jobs) for 3.1–3.3 and 3.4 is verified locally. Wave 4 is **done locally** with no CI run of its own:
> the full suite reported `5 failed, 1642 passed, 17 skipped` against `6 failed, 1584 passed, 17
> skipped` on a `c38fd4c` worktree — **zero new failures**, and the five are a pre-existing
> order-dependent gate/security family that passes per-module and is green in CI. Wave 5 is `done`:
> **5A** makes receipts and records reproducible (local roots become `<home>`/`<tmp>`, the user name
> `<user>`, evidence tails untouched) and regenerates all fifteen records plus the tagged-run receipt
> under the pre-release tag line `v27.0.0-wave5`; **5B** is this release prep — namespace and
> headless-browser CI gates, the release-document sweep and the `27.0.0` lockstep. CI run
> [49172018320](https://github.com/MAHDI-AQ/hermes-swarm-native/actions/runs/49172018320) at `07026e2`
> is green 5/5 on the tree this prep starts from.
> **`v27.0.0` is tagged**: annotated tag object `08c9372`
> (`08c9372b6972e7335b9dcf72afcb717d0ccdbb9d`) at commit
> `5aad76d` (`5aad76d8494d0cd96eb57eee0ef50c8fe1e9065e`), pushed to `origin` and read back as
> `08c9372` → `5aad76d`; `git describe --tags --always --dirty` on the tagged tree prints exactly
> `v27.0.0` (no `-dirty`). That exact tree is CI run
> [49189565557](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/49189565557) — all six jobs green
> (ubuntu `1668 passed, 29 skipped`, macOS `1669/28`, Windows `1676/21` over `1697` collected; desktop
> `138` SSR surface checks (`12` of them `LaneDetail`) plus `135` headless-Chromium checks; host doctor
> `27.0.0`, 9 tools, 18 hooks; docs consistency `OK`) — and the tagged-run receipt is
> [`receipts/swarmbench-v27.0.0-5aad76d.json`](receipts/swarmbench-v27.0.0-5aad76d.json), `tag_commit`
> `5aad76d8494d0cd96eb57eee0ef50c8fe1e9065e`, `git_describe` `v27.0.0`, `15/15` rows `PASS`. The tag is
> the release: no GitHub Release object and no marketplace listing accompanies it.
> **Count correction (2026-12-14, post-tag).** The tag message was cut at `5aad76d` before this reading was
> fixed, so it still quotes the earlier `97` surface-check figure and omits the headless-Chromium count.
> The tag object `08c9372` is deliberately not edited; the counts above are the ones the desktop job logs
> actually print.
> Branch `v27-engine-perfection` was cut from `4d85bad`, which sits on the annotated `v26.0.0` tag
> (`5e80efb`). Results live only in [`IMPLEMENTATION-LOG.md`](IMPLEMENTATION-LOG.md) — if a wave is not
> recorded there with its command and output, it did not happen.

**Source plan:** [`docs/consultation/v27.md`](../consultation/v27.md) — the external consultant's
`v27.0` master engineering specification. It turns the 120 findings from
[`docs/v27-discovery/`](../v27-discovery/README.md) into five waves, implements **every actionable
finding**, and protects the 20 `SOLID` items from the discovery scorecard.

**Horizon and gate:** [`docs/ROADMAP.md`](../ROADMAP.md) carries the v27.0 row and the standing
constraints that outrank any feature in this plan.

---

## Hard invariants

A wave that breaks any row is rejected regardless of what it buys. These hold for all five waves.

| Invariant | What it means | Oracle |
|---|---|---|
| **Exactly nine public tools** | `PUBLIC_HIVE_TOOL_NAMES` stays `hive_scope`, `hive_spawn`, `hive_post`, `hive_inbox`, `hive_memory`, `hive_artifact`, `hive_task`, `hive_review`, `hive_submit`. New capability is an `action` enum value, a gateway route under `/api/plugins/hermes-swarm/`, or a `/swarm <subcommand>` — never a tenth tool. | `python scripts/check_tool_namespaces.py --ours packages/plugin/plugin.yaml` |
| **100% plugin-only** | Zero edits to `hermes-agent` core, zero import of or coupling to `antigravity-hermes-bridge`. Host capability is feature-detected with a stock-host fallback. | `git ls-files` (no core/bridge files); import scan under `packages/` |
| **Additive persistence only (v27 schema v9)** | v27 adds no table and no column: the schema stays at v9 at the v27.0.0 tag and `store_schema.py` carries **no v27 migration** (`git diff --stat v26.0.0..HEAD -- packages/plugin/store_schema.py` is empty); `LINEAGE_SCHEMA_VERSION` stays `2`. New v27 state lives in existing surfaces — `runtime_kv` (`scope_metrics_json`, the campaign round fence), `steps.status`/`spec_json` (pause) and existing JSON columns — so every v25/v26 database opens in place with no migration step and zero data loss. Board API stays `"v": 3` and only gains keys. (Wave 28.7 later bumped the live tree to schema v10; see [`docs/v28/IMPLEMENTATION-LOG.md`](../../v28/IMPLEMENTATION-LOG.md).) | at the v27 tag the schema was v9 and lineage was `2` (no v27 migration); the diff above is empty; older cockpit payload still renders |
| **The 20 `SOLID` surfaces stay solid** | No regression of `TOPO-04`, `TOPO-09`, `PROJ-01`, `PROJ-03`, `PROJ-04`, `MOD-01`, `MOD-03`, `MOD-07`, `MOD-08`, `CTX-02`, `FRIC-06`, `VER-04`, `UX-04`, `SILENT-10`, `LIFE2-01`, `LIFE2-04`, `LIFE2-06`, `OBS-01`, `OBS-08`, `SIMP-06`. Each keeps its current behaviour and its existing test. | The discovery classification in [`summary-scorecard.json`](../v27-discovery/summary-scorecard.json), re-checked per wave |

> **Erratum — the tag message's persistence claim is stale.** The annotated `v27.0.0` tag object
> `08c9372` still says *"Additive persistence 9 → 10"*. It did not at the v27 tag: the schema was v9,
> `LINEAGE_SCHEMA_VERSION` was `2`, and no v27 migration exists. The tag is immutable and was
> deliberately not rewritten, so **the tag message is not authoritative for the persistence contract**
> — the invariant row above, `packages/plugin/store_schema.py` and `CHANGELOG.md` are. Recorded as
> finding `D1` in the [v27 completion report](../consultation/07-v27-completion.md), which carries a
> matching erratum at its end.

Also unchanged from v26, and equally non-negotiable: fail-safe handlers (never raise; return
`{"ok": false, "error": …}`), hooks that are no-ops without a swarm, independent read-only verdicts, no
self-approval, human-only `needs_you`, append-only open-scope messages, and read-only `?mode=ro` GET
routes.

### Retracted: line-count quotas

There is **no LOC quota and no module-size ceiling** in v27. The v24-era `<=1,100` L rule is retracted in
[`docs/ROADMAP.md`](../ROADMAP.md) and replaced by cohesive domain ownership. Do not split
`pre_tool.py`, `scope_lifecycle.py`, `capacity.py` or `shell_lex.py` to reduce a line count, and do not
plan a wave around "delete N lines". A shared helper is extracted only when duplicate copies of the same
rule have diverged and cause behavioral difference.

---

## Wave map

The order is fixed: a wave starts only after the previous wave's row in
[`IMPLEMENTATION-LOG.md`](IMPLEMENTATION-LOG.md) carries its evidence. Findings IDs are the discovery
IDs; the wave text and `file:line` detail are in the [source plan](../consultation/v27.md).

| Wave | Theme | Findings in scope | Exit condition |
|---|---|---|---|
| **1** | Test-suite acceleration and deterministic foundation | `SIMP-09`, `FRIC-08`, report 4 `G4` | The full `pytest` run is fast enough to run after every wave instead of timing out, the suite is order-independent serially and under `pytest -n auto`, and worktree creation no longer probes submodules when `.gitmodules` is absent |
| **2** | Ground-truth verification and anti-gaming | `VER-01`–`VER-10`, `CTX-08`, `CTX-09`, `PROJ-06`, `PROJ-08`, `MOD-10`, `TOPO-05`, `SILENT-03` | `verified` means the judge inspected and executed the real candidate or integrated tree (never a stale `project_root`), combined multi-lane merges are tested before `project_root` moves, judges receive base SHA + bounded unified diff, and worktree commit failures fail honestly |
| **3** | Agent experience (AX): tools, topology, context, models, friction | `TOOL-01`–`TOOL-10`, `TOPO-02/03/06/07/08/10`, `PROJ-02/05/07/09/10`, `MOD-02/04/05/06/09`, `CTX-01`–`CTX-07`, `CTX-10`, `FRIC-01`–`FRIC-10`, `SILENT-03` | Every builder inherits skills and parent `mcp-*` toolsets safely, receives diffs/`base_sha`/port leases, never loses a human `steer` behind chatter, regains its paths after compaction, and runs a `P3` fix in a 3-turn loop |
| **4** | Lifecycle integrity, silent-bug elimination, CLI parity, Cockpit perfection | `SILENT-01`–`SILENT-09` (incl. `SILENT-06` time travel), `LIFE2-02/03/05/07/08/09/10`, `UX-01`–`UX-10`, `OBS-02`–`OBS-10`, `SIMP-03`, `SIMP-07` | No silent config/fork/lock bug remains, campaigns advance rounds autonomously, every Desktop action is reachable from CLI/SSH (`reply`, `approve`, `reject`, `fork`, `retire`, `/swarm-goal`), Arabic RTL and Settings are wired, and Cockpit tabs are error-bounded |
| **5** | `SwarmBench` expansion, CI gate parity, clean `v27.0.0` release | bench rows 11–15 covering Waves 1–4 behaviour; `.github/workflows/ci.yml`; release docs | Five new end-to-end scenarios (rows 11–15) are green, tagged-run receipts are archived under `docs/v27/receipts/`, CI runs the browser and namespace checks, and every document agrees with the tagged commit before the annotated `v27.0.0` tag |

Recorded: Wave 1 `done` (CI `49091393606`); Wave 2 `done` — 2A/2B/2C landed, CI `49100718766` green
for 2A/2B, 2C local-only; Wave 3 `done` (CI `49137394440` for 3.1–3.3, 3.4 local-only); Wave 4 `done
locally` (no CI run of its own, zero new failures against `c38fd4c`); Wave 5 `done` — **5A** receipt
privacy and reproducibility, **5B** CI gate parity, the release-document sweep and the `27.0.0`
lockstep, and **5C** the annotated `v27.0.0` tag at `5aad76d` plus its tagged-run receipt. Rows, evidence and the named
caveats: [`IMPLEMENTATION-LOG.md`](IMPLEMENTATION-LOG.md).

## Read order

1. [`docs/ROADMAP.md`](../ROADMAP.md) — the horizon row and the standing constraints.
2. [Source plan §0](../consultation/v27.md) — the core directives for the implementing agent.
3. The wave you are about to build, plus its section in the [implementation log](IMPLEMENTATION-LOG.md).
4. The four exit targets and stop conditions in the [v26 plan](../v26/AUTONOMIC-SWARM-PLAN.md) where they
   still apply (all four quantitative targets and the fail-safe/governance rows carry forward; the module
   ceiling does not).

## Not in v27

- A tenth public tool, any host-core edit, or any dependency on `antigravity-hermes-bridge`.
- A schema rewrite or a Board API version bump. The v27 schema stays at v9 (no migration) and Board
  API stays `"v": 3`; see the erratum above.
- Deleting features to save effort: half-wired capabilities are finished end-to-end instead.
- Line-count work of any kind — splitting, inlining, or "reduce LOC" targets.
