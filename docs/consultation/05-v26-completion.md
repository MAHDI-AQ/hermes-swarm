# Report 5 — v26.0 completion review: from the autonomic-swarm plan to a tagged release

**Audience:** external Principal Architect. **Scope:** the `v26.0` programme end to end — the plan, its four
waves, the SwarmBench harness, the eight production gaps the bench found, the release evidence, the
`v26.0.0` tag, and what is still open. **Basis:** the repository at `35d678f` (code identical to the
tagged tree `dfa85db`; the only later commit adds `docs/v27-discovery/`), the Git history and tags, and
the GitHub Actions API and artifacts.

Two rules govern this report, and they are the project's own: **every row names the command, run id,
SHA or file that produced it**, and **a documented claim that the evidence contradicts is reported as a
conflict, not smoothed over**. No runtime code, test, configuration or Git state was changed in this
pass; the only file written is this report.

---

## 1. Identities: ten commits, two tags, nine runs

The v26 programme spans two release tags and a run of untagged commits. Conflating them is the commonest way
a completion claim goes wrong, so they are separated first.

| Identity | Commit | Tag | GitHub Actions run | What the evidence covers |
|---|---|---|---|---|
| v25 released artifact | `d13d2d5` | annotated **`v25.0.0`** (tag object `28479eb`) | [`48961535052`](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/48961535052) — success | The production-readiness gate, 101 questions, OS-02 exception |
| Wave 1 (`v25.1`) | `a7df413` | **none** | [`48985019000`](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/48985019000) — success | Invisible plumbing; branch `v25.1-invisible-plumbing` is the artifact |
| Wave 2, first half (`v25.2`) | `095ea92` | **none** | [`48994114000`](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/48994114000) — success | Cross-session history and host resilience |
| Wave 2, final (`v25.2`) | `9e26719` | **none** | [`49000572842`](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/49000572842) — success | Dual-DB lifecycle and Past Swarms cockpit |
| Wave 3 (`v26.0`) | `717da95` | none | [`49027464959`](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/49027464959) — **failure (macOS only)** | Elastic sizing, failure reshaping, reversibility |
| Wave 3 fix | `05f8a45` | none | [`49028398723`](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/49028398723) — success | macOS preflight-overhead test relaxation |
| Wave 4 + gap fixes | `6172e02` | none | [`49063519352`](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/49063519352) — success | SwarmBench and the eight production-gap fixes |
| Release lockstep | `121331f` | none | [`49066044671`](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/49066044671) — success | Version `26.0.0` in every lockstep location |
| **Tagged release** | **`dfa85db`** | annotated **`v26.0.0`** (tag object `c1901c1e`) | [`49066868054`](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/49066868054) — success | The exact tagged tree; five jobs; install, desktop, doctor |
| v27 discovery | `35d678f` | after `v26.0.0` | docs-only | 120-question read-only audit frozen at `dfa85db` |

Run conclusions and `headSha` values above were re-read from the GitHub API
(`gh run view <id> --json headSha,conclusion`), not copied from the docs. Eight of the nine runs are
green; the one red run is the first Wave 3 commit, and its cause and fix are in §6.3.

The annotated tag `v26.0.0` was created at **2026-12-13 07:38:42 +0300**, 21 seconds after run
`49066868054` finished, and is pushed to `origin` (`refs/tags/v26.0.0^{}` → `dfa85db`). It is annotated
but not GPG-signed. **There is no `v25.1` tag and no `v25.2` tag**, locally or on the remote; the planned
`v25.2-dual-store` and `v26-autonomic-lifecycle` branches were never cut. Waves 1–2 therefore have no
independently installable release artifact — the branch is the only pointer, and their changes are
folded into the `26.0.0` version.

**Distribution status:** there is **no GitHub Release** for `v26.0.0` (or any tag) and **no marketplace
listing**. `gh release list -R MAHDI-AQ/hermes-swarm` returns empty (exit 0), and the repository's own
status text says the same. The tag is the release artifact: install from `git checkout v26.0.0`.

---

## 2. The plan and its four waves

The plan is [`docs/v26/AUTONOMIC-SWARM-PLAN.md`](../v26/AUTONOMIC-SWARM-PLAN.md), indexed by
[`docs/v26/README.md`](../v26/README.md). Its design principle is to move plumbing below the waterline:
*"the operator types one sentence, walks away, and gets either verified work or one precise question."*
Three properties define done — no wasted turns, no false alarms, no lost work — and every wave must move
the same four programme metrics or it does not ship (§4).

| Wave | Release label | Scope | Exit targets | Implemented at | Tag |
|---|---|---|---|---|---|
| 1 | `v25.1` | Path virtualization, implicit human claims, event-driven claim waits, auto-oracles, in-submit verification | SwarmBench rows 1–3, 9 | `a7df413` | none |
| 2 | `v25.2` | Cross-session history/catalog, same-repo guard, dual-DB lifecycle, retention/privacy, host resilience | Rows 4–7 | `095ea92`, `9e26719` | none |
| 3 | `v26.0` | Elastic auto-sizing and fused launch, failure reshaping, refinery→verifier chain, Primary arbitration, undo/harvest/export | Rows 8, 10 | `717da95` | none |
| 4 | SwarmBench | Ten scripted end-to-end scenarios + five suite checks, deterministic mock model, four metric assertions per row | 10/10 scenarios green | `6172e02` | folded into `v26.0.0` |

**Plan versus implementation.** Wave 4's plan sketch and the shipped bench differ by design, and the plan
says so: shipped row 6 is flaky/bad-lane recovery, row 7 is provider outage, and row 10 is the
phone-remote cockpit — not the sketch's dual-session, tombstone and course-correction rows. The
authoritative contract is [`docs/SWARMBENCH.md`](../SWARMBENCH.md), not the plan's early table. Likewise,
the plan named a new `_guard/virtual_paths.py`; the shipped virtualization lives in
`packages/plugin/_hooks/pre_tool.py` (`_virtualize_structured_entry`, around line 2208), which is part of
why that module is now 4,132 lines (§7, §10).

**Programme scale:** `git diff --stat d13d2d5 dfa85db` reports **125 files changed, +30,578 / −449**. At
the tagged tree the plugin has 143 runtime Python files (104,304 lines), 128 Python files under `tests/`,
and 25 desktop ES modules bundled into a 25,101-line `plugin.js`. The public surface did not grow: still nine `hive_*`
tools, Board API still `"v": 3`, schema `SCHEMA_VERSION` 8 → 9 and `LINEAGE_SCHEMA_VERSION` 1 → 2, both
additive (`packages/plugin/store_schema.py:14,19`).

---

## 3. What shipped

### 3.1 Wave 1 (`v25.1`) — invisible plumbing

| Capability | Where it lives | What an operator sees |
|---|---|---|
| Read **and** write path virtualization | `_hooks/pre_tool.py` (`_virtualize_structured_entry`, `_virtual_*` helpers) | A lane that names `project_root/...` is transparently rewritten into its own worktree/scratch; no `path escape` turn is burned. A denied path stays denied and names the clamp. |
| Prompt/environment sanitization | `_runner/work_packet.py`, child env `SWARM_WORKSPACE_ROOT` | The packet teaches repo-relative paths, not absolute ones the lane may not use. |
| Causal human co-editing | `_guard/root_latch.py` (new), `_hooks/post_tool.py`, `_runner/worktrees_handback.py` | Files edited or dropped by the human are `human:external` claims ("Edited by you"), not `project_root_escape`; integration merges around non-overlapping human edits. |
| Event-driven claim waits | `_bus/claims.py`, `_tools/tasks.py`, `_runner/wake_steer.py` | `hive_task(claim)` supports `wait_on_conflict` (default), parks at zero token cost, and wakes on `claim.released`; a waiter outliving the lease expires with a typed reason. |
| 200 ms toolchain preflight | `_oracles/preflight.py` (new), persisted in `scopes.oracle_manifest_json` | Available runners/commands are known before the first worker turn. |
| Built-in fallback oracles | `_oracles/builtins.py`, `glue.py`, `runner.py` (new) | Deterministic validators by extension (HTML/JS, Python, JSON/YAML/TOML, Markdown links) when a repo has no suite. |
| In-submit verification | `_tools/submit.py` | `hive_submit(done)` runs the evidence command/oracle itself; success binds evidence to the tree SHA, failure returns `verification_failed` with `command`, `returncode`, `stderr_tail`. |

Pinned by `test_v251_claim_wait_queue.py`, `test_v251_human_coedit.py`,
`test_v25_wave14_auto_oracles.py`, `test_v26_wave1_path_virtualization.py`.

### 3.2 Wave 2 (`v25.2`) — cross-session memory and host resilience

| Capability | Where it lives | What it buys |
|---|---|---|
| Swarm catalog + same-repo lock | `_bus/lineage.py` (`swarm_catalog`, `workspace_locks`, lineage v2), `_bus/archive.py` (new) | Closed swarms stay browsable; a second tab cannot silently take a repo another live session is using (typed `attach`/`queue`/`isolated_branch` choice). |
| Owner-scoped history | `hive_scope(history \| inspect_archive)`, `GET /swarms`, `/swarm history`, desktop Past Swarms drawer | Verdicts, cost, summary and diffs survive host session pruning; leaf workers stay fenced. |
| Close capsule | `member_snapshots`, `scopes.close_capsule_json` (schema 9) | `/telemetry` and `/transcript` fall back to swarm-owned telemetry when host rows are gone. |
| Two-tier retention | `_watchdog/retention.py` | 24 h: scratch and merged worktrees; 14 d: unreferenced blobs + VACUUM, but never a DB/capsule while the owning host session (or its lineage tip) exists. |
| Privacy tombstone | retention sweep + catalog | Deleting the parent chat purges the swarm partition, CAS blobs and catalog row, unless pinned. |
| Shadow git for non-git folders | `_runner/shadow_git.py` (new) | Diffs, tree-SHA evidence and one-click undo in a plain folder without creating `.git` in it. |
| Host/update and provider resilience | `_runner/hermes_bridge.py`, `_runner/child_turn.py`, `_watchdog/service.py`, `_hooks/pre_tool.py` | Host schema canary with fallback; provider `401/402/quota/ConnectionRefused` parks in `paused_provider` with no burned attempt; sleep gap shifts stall deadlines; missing workspace pauses rather than crashes. |
| Unknown-tool default deny | `_policies/capability.py` | Unannotated `mcp__*`/third-party tools are mutating/Tier-3 for a vision-only Primary and read-only judges unless `readOnlyHint` or a strict read-verb allowlist applies. |

Pinned by `test_v25_2_cross_session_history.py`, `test_v25_wave23_host_resilience.py`,
`test_v25_2_dual_db_lifecycle.py`, `test_v25_2_history_ux.py`.

### 3.3 Wave 3 (`v26.0`) — elastic, self-healing, reversible

| Capability | Where it lives | Behaviour |
|---|---|---|
| Turn-0 blast-radius sizing | `_bus/profiles.py:estimate_profile` (line 1032), `schemas.py` `profile` | Unset/`auto` resolves to `P3` (single file), `P5`/`P7` (multi-file), `P9`/`P12` (multi-surface); `DEFAULT_PROFILE` remains `P5` for an explicit default. |
| Fused launch | `hive_scope(action='launch', auto_team=True)` (`_tools/scope.py:973`) | Open + preflight + initial DAG + turn 1 in one call; `auto_team` defaults true. |
| Live promotion/retrenchment | `_bus/profiles.py:promotion_decision` (line 1223) | Coordinator climbs `P3→P5→P7→P12` only on ready-step fanout, and retrenches surplus lanes; cockpit density follows `profile.ui.surface`. |
| Reshape before attempt 2 | `_bus/autonomic.py:reshape_step_for_failure` (line 133) | `timeout` / `context_length_exceeded` / `loop_entropy` split into file-scoped sub-steps instead of a blind retry. |
| Conflict chain | `_bus/autonomic.py:ensure_conflict_refinery` (line 360), `promote_chained_verifier` (594) | Merge conflict creates a seeded `@refinery` step plus an independent chained `@verifier`; the verifier becomes claimable once the refinery submits. |
| Bounded Primary arbitration | `_bus/autonomic.py:arbitrate_level3_question` (line 824) | A level-3 question is answered from prior context by one bounded read-only Primary turn; only genuine ambiguity mints `needs_you`. |
| Completion receipt + undo | `_tools/scope_lifecycle.py:build_completion_receipt` (1804), `undo_scope_git` (2147), `undo_scopes` (2326) | Every close records files, commits, checks, verdicts, cost; `/swarm undo` restores `git_base_sha` (or shadow baseline) while preserving `swarm/<scope>/integrate`. |
| Partial harvest | `scope_lifecycle.py:harvest_partial` (2459) | Lands only `done`+`verified` lanes; blocked lanes are named in the manifest and pushed to backlog. |
| Proof capsule / export | `scope_lifecycle.py:export_capsule` (2814), `export_snapshot` (3004), `/swarm export` | Self-contained, secret-redacted single-file HTML (or JSON) with DAG, diffs, check output, verdicts, screenshots, cost. |
| Repo flywheel | `_bus/playbooks.py:record_repo_toolchain` (221), `repo_toolchain` table | Verified per-repo facts (`test_cmd`, package manager, layout) are reused; unverified facts are stored but never served as defaults. |

Pinned by `test_v26_wave3_elastic.py`, `test_v26_wave32_autonomic.py`,
`test_v26_wave33_reversibility.py`.

**Pause/resume is not new in v26.** `/swarm pause`/`resume` shipped earlier; v26's contribution is that a
provider outage or sleep parks a lane without burning an attempt and resumes idempotently, and that undo
and harvest give the operator a way back after a landing.

### 3.4 Wave 4 — SwarmBench

Covered in §4. It is both a test suite and a release gate: ten scenarios, five suite checks, four metrics
asserted per row, records shaped like the v25 audit findings so one schema serves both.

---

## 4. SwarmBench: the ten-scenario harness and 15/15

### 4.1 Design

`packages/plugin/tests/swarmbench/` contains one module per scenario, a loopback-only deterministic SSE
mock model (`mock_model.py`), the room/ledger harness (`harness.py`), the metric evaluator
(`metrics.py`), the finding-shaped record writer (`record.py`), a runner and a pytest entry point.
`ModelClient` refuses any non-loopback URL, and a suite check greps every scenario for provider/model
literals, so a scenario cannot silently reach a provider or pin a model.

Real in the bench: `hive_scope(launch)`, profile estimation, the 200 ms preflight, the `pre_tool` guard
(path virtualization, clamps, claims, escape attribution), `hive_spawn`'s worktree provisioner,
`hive_submit` (contract, evidence, in-submit oracle), the close gate and receipt, lineage/archive reads,
the close capsule, shadow git, `harvest_partial`, `undo_scope_git`, provider park/resume, and the FastAPI
board routes. Faked, and only these: the host `PluginContext` (`dispatch_tool` returns a fake subagent
id), a minimal host `state.db` (`sessions`/`model_usage`/`messages`), and the model itself.

### 4.2 The ten rows

| # | Scenario | What it proves |
|---|---|---|
| 1 | P3 one-file static app | `profile: auto` → `P3`; built-in HTML/JS oracle runs inside `hive_submit`; one builder + one judge; zero coordinator overhead |
| 2 | P7 overlapping feature | Every project-root write is rewritten into a worktree (`0` path errors); conflict reaches `@refinery`/`@verifier`; close is verified |
| 3 | Human live co-editing | Operator `README.md` edit + dropped `logo.png` are the human's, not `project_root_escape`; merge keeps the human file |
| 4 | P5 knowledge synthesis, non-git | Plain folder via shadow git; doc oracle governs submit; independent verifier check recorded |
| 5 | Cross-session archive and prune | After host session rows are deleted, `hive_scope(history)` still returns verdicts, cost, summary, steps |
| 6 | Flaky / bad-lane recovery | Broken relative link rejected once by the markdown oracle, fixed submit lands; dead lane reshape is typed; exactly one injected failure |
| 7 | Provider outage and laptop sleep | `429` + `ConnectionRefused` park with `0` burned attempts; a 4 h tick jump does not kill the lane; `/swarm resume` is idempotent |
| 8 | Non-git undo exact restore | After rewrite, add and delete, undo returns the folder byte-for-byte (sha256 per path) |
| 9 | Partial harvest | Two verified lanes land, blocked lane excluded and named with `queue_state: no_branch`, scope cancelled, `swarm.db` kept |
| 10 | Phone-remote cockpit | Board payload API `v3`, under 96 KB at `board_limit=20`, live scope present, foreign viewer refused |

### 4.3 Composition of the 15

Ten parameterised scenario tests plus five suite checks in `test_swarmbench.py`:
`test_records_are_finding_shaped`, `test_gate_fails_when_a_metric_regresses`,
`test_mock_model_is_loopback_only_and_really_sse`, `test_plan_rows_are_covered_one_to_one`,
`test_scenarios_never_hardcode_a_provider_or_model`. 10 + 5 = **15**, which is the `15/15` claim. Note
that [`docs/SWARMBENCH.md`](../SWARMBENCH.md):102 names only four of the five checks in its parenthetical
("record-schema, metric-gate, mock-model and plan-coverage"); the fifth (no hardcoded provider/model) is
missing from the prose but present in the file.

### 4.4 Result at the tagged commit

The suite is part of the full pytest run, so `15/15` is covered by the green tagged-tree run
`49066868054`. To verify the claim rather than the summary, the ten SwarmBench records uploaded by that
run were downloaded and parsed:

- ten records, each stamped `"commit": "dfa85db9bef0764dedcc3434e3c182d63135e798"`;
- every record's `swarmbench.extras.gaps` is `[]` and `checks_failed` is `""`;
- profiles: `P3` (rows 1, 5), `P5` (3, 4, 7, 8, 10), `P7` (2, 6, 9);
- row 10 `state_bytes = 34,123`, route `200`, phone say `200`;
- measured at that run: cold start **0.266 s – 0.891 s** (targets 10 s P3 / 20 s P5–P7), wasted
  guard/retry **0.00 %** except row 6 at **12.5 %** (one rejected submit on 8 turns, exempt by design),
  false-positive interrupts **0** on every non-exempt row, survival **1.0** on every non-exempt row.

| Metric | Target | Tagged-run result | Source |
|---|---|---|---|
| Wasted guard/retry ratio | `< 2 %` | 0.00 % on 9 rows; row 6 12.5 %, exempt (injects one failure) | `swarmbench-*.json` metrics |
| False-positive human interrupts | `0` | 0 on every row; row 7 exempts the metric | same |
| Cold start | `< 10 s` P3, `< 20 s` P5/P7 | 0.266 – 0.891 s | same |
| Cross-session survival | `100 %` | 1.0; row 1 skips the metric | same |

**Doc/record drift:** [`docs/SWARMBENCH.md`](../SWARMBENCH.md):143-148 reports cold start `1.13–8.11 s`,
says only **two** rows exempt one metric (row 6 metric 1, row 7 metric 2), and calls the empty field
`production_gaps`. The tagged-run records show `0.266–0.891 s`, **three** exemptions (row 1 `survival`,
row 6 `wasted_retry`, row 7 `human_interrupts`), and store gaps under `swarmbench.extras.gaps`. The
differences do not change a pass/fail, but they are exactly the kind of stale numbers a reader would cite
as current.

---

## 5. The eight production gaps the first bench run found

The first ten-row run did not fail the suite; it recorded eight product gaps. All eight are fixed, each
with a regression test that drives production code, and the rerun's records are empty. The table below is
condensed from [`docs/SWARMBENCH.md`](../SWARMBENCH.md):98-120; the test names were checked in the tree.

| # | Gap | Fix | Pinned by |
|---|---|---|---|
| 1 | Shadow git mistook a plain folder *inside* a checkout for a work tree (stripped `GIT_CEILING_DIRECTORIES`), so `ensure_shadow_repo()` refused it | `is_git_work_tree()` asks whether the enclosing repo actually owns the folder; unowned folder gets separated git-dir/work-tree, tracked subdirectory still refused (`_runner/shadow_git.py`) | `test_plain_folder_inside_a_checkout_gets_a_shadow_repo`, `test_tracked_subdirectory_still_refuses_a_shadow_repo` |
| 2 | `undo_scope_git` answered `not_a_repo` for a non-git root | Routes a non-git root through its shadow repo (`method: shadow-restore`); no shadow repo still refuses (`_tools/scope_lifecycle.py`) | `test_undo_scope_git_restores_a_non_git_scope_through_shadow_git`, `..._still_refuses_a_non_git_root_without_a_shadow_repo` |
| 3 | `shadow_git.undo` was a reset, not a restore: swarm-added files survived | Undo removes paths absent from the baseline tree, project root only, ignored vendor trees untouched (`_runner/shadow_git.py`) | `test_shadow_undo_removes_added_paths_and_restores_bytes` |
| 4 | `harvest_partial` could not name a lane that died before producing a branch | Owed lanes appended to `unverified` with `queue_state: no_branch`, step id and backlog follow-up (`_tools/scope_lifecycle.py`) | `test_harvest_partial_names_a_lane_that_produced_no_branch` |
| 5 | A judge's report write was refused in a non-git scope (no lane scratch to route into) | Guard mints confined per-owner/per-scope scratch and publishes the report as a CAS artifact; writes outside project root still refused (`_hooks/pre_tool.py`) | `test_gap5_judge_report_routes_to_cas_without_lane_scratch`, `test_gap5_judge_still_cannot_write_outside_the_project_root` |
| 6 | Conflict chain could create a `verify-integrate` lane with no claimable step, so close refused | Chained verifier released idempotently once the refinery submits (`_bus/autonomic.py`) | `test_conflict_chain_verifier_is_released_once_the_refinery_submits`, `test_conflict_chain_is_claimable_when_repaired_through_re_ensure` |
| 7 | `GET /swarms` refused an unrouted fresh session (`403`) while `hive_scope(history)` answered | Archive reads key on the authenticated session, not the routed viewer; routed leaf worker still fenced (`dashboard/routes_read.py`) | `test_gap7_swarms_answers_unrouted_fresh_primary_and_refuses_a_worker` |
| 8 | `POST /say` returned `400` for the room owner's own room-wide message (no `to`) | Room-wide owner `say` posts to the room scope (`to_session=''`, `room_wide: true`) and wakes no member; worker `say` still refused (`dashboard/routes_write.py`) | `test_gap8_owner_can_say_into_the_room_and_a_worker_cannot`, `test_gap8_lane_targeted_say_still_requires_a_recipient` |

**Teardown-only close refusals** are no longer recorded as gaps. Row 9 is terminal on purpose
(`Case.skip_close`: asserts closed/cancelled and kept `swarm.db`); rows 6 and 10 leave plan lanes the
scenario never runs, so the gate's correct refusal is kept as `close.gate_refused` in the record extras.
The escape hatches stay narrow: a forced close that lands **unverified**, a refusal naming an unverified
writer delta, or any failed check still records a gap, and `strict_close` rows still fail outright.

---

## 6. Release evidence

### 6.1 CI matrix at the tag

Run [`49066868054`](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/49066868054) at `dfa85db`:
**success**, five jobs, 04:29:48Z → 04:38:21Z (8 m 33 s).

| Job | Result | Suite / proof |
|---|---|---|
| `windows-latest · python 3.11` | success | `1330 passed, 21 skipped` in 457.02 s; install `--verify` OK; registration smoke 9 tools |
| `macos-latest · python 3.11` | success | `1325 passed, 26 skipped` in 277.57 s; install `--verify` OK |
| `ubuntu-latest · python 3.11` | success | `1324 passed, 27 skipped` in 171.70 s; install `--verify` OK |
| `host doctor · ubuntu-latest` | success | Real host CLI v1.0.3 installed; `hermes plugins doctor` on the installed tree: 9 tools, 18 hooks; negative fixture rejected |
| `docs consistency · ubuntu-latest` | success | Version lockstep, test-count location, relative links |

The run's downloaded `ci-receipt.txt` reads `commit=dfa85db…`, `plugin_version=26.0.0`,
`summary=1330 passed, 21 skipped`. Artifacts for that run include `swarmbench-records-*` (22,069–22,618 B
each), `ci-receipt-*` and `host-doctor-receipt`. **This is the strongest evidence in the package, and no
document cites it** — the docs cite run `49063519352` at `6172e02` instead (§7).

### 6.2 Install

Each OS job runs `install.py --dry-run`, `install.py`, then `install.py --verify` into a throwaway
`HERMES_HOME`. At the tag all three report
`verify: OK (version=26.0.0, files=163, skills=['swarm', 'swarm-cooperation'])`; the Windows install
manifest records 153 plugin files, the desktop half 2 files, skills 7 + 1, and config created with the
plugin enabled. The `host-doctor` job installs the real Hermes CLI (v1.0.3 in the log), runs
`hermes plugins doctor <installed tree> --ci` (exit 0, 9 tools/18 hooks), then proves the doctor fails on
a deliberately broken manifest.

One metadata defect: that job's `doctor-receipt.txt` line says `hermes=CLI missing`, because the final
`hermes --version` in the receipt step ran without the CLI on `PATH`. The same job's `doctor.txt` and log
show the CLI ran and the doctor passed. The receipt line is wrong, not the gate.

### 6.3 The one red run

Wave 3's first commit `717da95` is **red on macOS only** (run `49027464959`): the preflight hard-cap test
(`test_preflight_reports_exact_commands_and_hard_cap`) asserted `elapsed_ms < 200` and measured
**201.8 ms**. `05f8a45` relaxed the
test to `< 500 ms` with a comment that interpreter/module startup on macOS adds ~200 ms before the first
probe, and the next run (`49028398723`) was green. The production probe cap (`cap_s=0.06` in the test) is
unchanged; the *end-to-end* 200 ms claim is not enforced on macOS — worth knowing before quoting "200 ms
preflight" as a hard bound.

### 6.4 Version lockstep

At `dfa85db`, `26.0.0` is present in `packages/plugin/plugin.yaml:2`,
`packages/desktop/.hermes-package.json:4`, both bundled skills, `packages/desktop/plugin.js:102`
(`PLUGIN_VERSION_FALLBACK`), and the four Python manifest fallbacks (`_policies/config.py:98`,
`_bus/pool.py:44,48`, `_hooks/state.py:31,36`, `_board/room_auth.py:269`). The tag-run install verifies
`version=26.0.0`, and registration smoke prints `version=26.0.0, tools=9`.

### 6.5 Desktop bundle

The tag-run CI builds the bundle from source and reports: `v26.0.0 from 25 modules (25101 lines,
1076037 bytes, 461 top-level symbols, node --check OK)`. That matches the 25 source modules and the
line/byte figure in [`docs/SUPPORT-MATRIX.md`](../SUPPORT-MATRIX.md):111. A fresh rebuild in a scratch
copy of the tagged tree reproduced `plugin.js` **byte-for-byte**: sha256
`ef067e6ed07fe282c17f59348ad5402e554d15ad696c38e4ffa0012bd557c595`, identical to the tagged blob. The SSR
surface contract passes in CI on every OS; the headless Chromium suite (123 checks) is a local gate, not a
CI job.

### 6.6 The tag and the release tree

`v26.0.0` is an annotated tag at `dfa85db` (tag object `c1901c1e`), created 2026-12-13 07:38:42 +0300,
pushed to `origin`. The tagged tree has **454 files**. It contains no `summary.md`, no `__pycache__`, no
`*.db` and no SwarmBench records — `dfa85db` specifically removed the swarm-authored `summary.md` from the
tree. One scratch-looking file remains: **`notes.md`**, four lines (`# Plan / - one / - two (swarm)`).
"Clean release tree" is therefore true of build/test artifacts and false of author scratch, narrowly.

There is no GitHub Release and no marketplace listing, so the tag is the install pointer. The v25 audit
gate was **not re-run** for v26; its last result remains `records=101 passed=99 unresolved=2 blockers=0
accepted_exceptions=1`, exit 0, with OS-02 (P1, macOS TCC) a signed exception expiring **2027-03-12** and
ARCH-08 (P2) the one non-blocking FAIL ([`docs/v25/release-gate.md`](../v25/release-gate.md)).

---

## 7. Conflicts: where the docs and the evidence disagree

These are documentation defects, not runtime failures, but several would mislead a reader about the
release state.

| # | Document says | Evidence says | Severity of the conflict |
|---|---|---|---|
| 1 | [`README.md`](../../README.md):13, [`SUPPORT-MATRIX.md`](../SUPPORT-MATRIX.md):5, [`ROADMAP.md`](../ROADMAP.md):41, [`CHANGELOG.md`](../../CHANGELOG.md):8 all say `26.0.0` is **not tagged**; `v25.0.0` is the only tag | `v26.0.0` is an annotated tag at `dfa85db`, local and remote, created 07:38:42 +0300 | **High** — the reader is told the release does not exist |
| 2 | [`AUTONOMIC-SWARM-PLAN.md`](../v26/AUTONOMIC-SWARM-PLAN.md):3-9 header says "Wave 3 is next; Waves 3–4 … still planned and unstarted" | Wave 3 and 4 are implemented; §4 of the same file carries their evidence, and the tag exists | **High** — the plan's own status contradicts its body |
| 3 | CHANGELOG cites only run `49063519352` at `6172e02` for v26 | The tag commit `dfa85db` has its own green run `49066868054`, and `121331f` has `49066044671`; neither is cited | Medium — evidence under-cited; also `6172e02` predates the `26.0.0` bump and still has `version: "25.0.0"` in `plugin.yaml` |
| 4 | [`ARCHITECTURE.md`](../ARCHITECTURE.md):24-60 calls its inventory "current at `cf2d47e`", lists 23 desktop modules and `plugin.yaml` `25.0.0` | The tagged tree has 25 desktop modules, 143 runtime Python modules, 104,304 Python lines, and `26.0.0` | Medium — the "authoritative" architecture inventory is one release behind |
| 5 | [`ROADMAP.md`](../ROADMAP.md):58 and the plan's guardrail 6 / stop condition: **no module over 1,100 lines** | `_hooks/pre_tool.py` is **4,132** lines at the tag (3,309 at the v25 tag); `_tools/scope_lifecycle.py` 3,316; `_bus/capacity.py` 2,814; `_guard/shell_lex.py` 2,327 | **High** — a stated hard invariant is breached, and the stop condition says halt |
| 6 | [`ARCHITECTURE.md`](../ARCHITECTURE.md):60 honestly records that the `<=1,100` ceiling did **not** hold at `cf2d47e` (`pre_tool` 3,078) | Consistent internally, but directly contradicts ROADMAP/plan and was not carried into either | Medium — the honest note is in the wrong document to govern |
| 7 | [`SWARMBENCH.md`](../SWARMBENCH.md):92 says **two** rows exempt one metric; calls the empty field `production_gaps`; reports cold start 1.13–8.11 s | Tag records: **three** exemptions (row 1 `survival`, row 6 `wasted_retry`, row 7 `human_interrupts`); field is `swarmbench.extras.gaps`; cold start 0.266–0.891 s | Low–Medium — no verdict changes, but the quoted numbers are stale |
| 8 | `SUPPORT-MATRIX.md:93` names Hermes Agent `1.0.0` as the tested host | The tag-run host-doctor log installs **v1.0.3**; the doctor receipt falsely says `hermes=CLI missing` | Low — evidence is stronger than claimed, but inconsistent |
| 9 | CHANGELOG has entries for `25.0.0` and `26.0.0`, nothing between | `v25.1` and `v25.2` added 6,823 / 4,912 / 5,193 lines across three commits and are absent from the changelog; the `26.0.0` entry describes only Wave 3/4 features | **High for a changelog consumer** — two waves of behaviour have no changelog entry |
| 10 | Plan module map lists `_guard/virtual_paths.py` as new | No such file; virtualization is in `_hooks/pre_tool.py` | Low — plan drift, and the cause of some of gap #5 |
| 11 | Release-tree cleanliness claim | `notes.md` (swarm-authored scratch) is tracked at the tag | Low — cosmetic, but `summary.md` was removed for the same reason |
| 12 | v26 "CI-green at `6172e02`" is used as the release run | The tagged tree is green too (`49066868054`), with identical counts; the docs simply never updated after 07:38 | Medium — the correct run exists but is unlinked |

The pattern is consistent: the release docs were last edited at 07:19 (the lockstep commit), the tag was
cut at 07:38, and only `docs/v27-discovery/` was updated afterwards. No post-tag pass reconciled the
release docs.

---

## 8. What remains open: v27 discovery

[`docs/v27-discovery/00-executive-summary.md`](../v27-discovery/00-executive-summary.md) is a read-only
audit of `dfa85db` (**tag `v26.0.0`**), 120/120 questions across 12 domains, every row carrying
`file:line` and a measured metric or probe. It fixes nothing.

| Dimension | Result |
|---|---|
| Classification | 20 SOLID · 44 FRICTION · 30 HALF_WIRED · 19 SILENT_BUG · 7 MISSING |
| Severity | **2 P0 · 17 P1 · 73 P2 · 28 P3** |
| Merge integrity | 120/120 ids, 0 duplicates, 0 missing, 0 extra; 331 unique refs (357 citations); 0 absent files |
| Method limit | no live-model run; four rows unmeasured; probes on scratch copies |

### 8.1 The two P0s

| ID | Finding | Why it is P0 |
|---|---|---|
| `VER-01` | **The verifier judges the wrong directory.** Worktrees are provisioned only for writers (`_tools/spawn.py:1033`); a read-only verifier gets no worktree and no `cwd` (`_runner/spawn.py:532`), so its shell and `read_file` run in the inherited `project_root` while the coder's edits wait on the integrate branch. Step-level verification is verification of the pre-change tree. | The product can mark work `verified` without ever exercising the change. |
| `CTX-05` | **Steers are silently dropped.** The wake renders only the newest 20 unread messages (`_runner/wake_steer.py:596`) but advances the watermark past every unread id and marks every unread steer delivered (`:644`). A steer older than the newest 20 posts is neither shown nor redelivered. Measured: 27 unread (1 steer + 26 info) → 20 rendered, steer absent. | Operator intent can vanish while the UI says it was delivered — fatal to "type one sentence and walk away". |

### 8.2 The 17 P1s, by cluster

| Cluster | IDs | Common failure |
|---|---|---|
| Verification loop | `VER-02`, `VER-03`, `VER-06`, `CTX-09` | No agent ever runs tests on the **combined** tree; empty `evidence_cmd` accepts `python --version`-class evidence; no base→head diff is emitted to the verifier; `shadow_git.diff` has zero callers. |
| Steering and prompt truth | `CTX-03`, `CTX-04`, `CTX-07`, `CTX-08` | Post-compaction prompt drops worktree/allowed paths/acceptance; packet contradicts itself on batching and QA taxonomies; Reflexion rules never leave quarantine (`playbooks_opt_in` false, no promotion caller); blinding leaves memory facts and board unfiltered. |
| Silent failure and lifecycle | `SILENT-01`, `SILENT-04`, `SILENT-06`, `LIFE2-02` | 560/1,482 handlers swallow with no log/counter and malformed `config.yaml` returns `{}` after reporting YAML ok; epochs advance only if the LLM calls `campaign_next_epoch`; fork records a non-git 16-hex fingerprint as `git_base_sha`; same-repo lock is advisory under `suppress(Exception)`. |
| Harness and tool seam | `TOOL-01`, `PROJ-08`, `MOD-10` | Child drops host skills and every parent MCP toolset; submit silently passes binary/notebook/large content and swallows commit failures; a step requiring `verdict_data`/`structured_output` can never submit because validation flattens the containers. |
| Human control | `UX-03`, `UX-05` | `/swarm-goal` is not a course correction (inserts a new campaign at epoch 0, never touches lanes); the CLI cannot resolve an escalation — only the Desktop card can. |

**P2 mass** is concentrated in `TOOL` (8), `TOPO` (8), `FRIC` (8), `OBS` (7) and `SIMP` (7): missing
observability ("why is nothing moving", self-telemetry, error boundaries), topology options that are
half-wired, and a duplication tax the reports size at 10–15k lines of subtraction. P3 (28) is spread
across every domain (1–3 each) as polish.

**Recommended order from the audit, not a new verdict:** `VER-01` → `CTX-05` → the rest of the
verification loop (`VER-02`/`VER-06`/`VER-03`/`CTX-09`) → write-only plumbing (`SILENT-06` → `LIFE2-02` →
`SILENT-04` → `SILENT-01` config) → observability (`OBS-10`/`OBS-05`/`OBS-09`).

---

## 9. Known limits and deferred items

| Limit | Status / consequence |
|---|---|
| No GitHub Release, no marketplace listing | Explicit in this report and in the repo. The tag is the artifact. |
| `v25.1` / `v25.2` have no tags and no separate branches | The branch head was the artifact; the release jumps `v25.0.0` → `v26.0.0` across two untagged waves. Rollback to `v25.1`/`v25.2` means a commit SHA, not a tag. |
| OS-02 (macOS TCC-protected paths) | Signed P1 exception, **not** a PASS; expires `2027-03-12`; the manual non-FDA Mac checklist is still owed before the next release. |
| v25 audit gate | **Not re-run for v26**, although the plan's stop conditions name it as a gate. The latest score remains `records=101 passed=99 unresolved=2 blockers=0 accepted_exceptions=1` against `3857258`; v26 code was never scored by `audit_score.py`. |
| Desktop app | SSR contract and local Chromium suite pass; a **real Hermes Desktop mount is `Unverified`**, and CI does not run `browser_verify.mjs`. |
| Live gateway E2E | Not run in this pass; the gateway is "tested at process level only". |
| Host versions | Only v1.0.3 (tag run) / v1.0.0 (local matrix) exercised; `>=0.21.4,<1.0.0` is `Unverified`. |
| Feature scenarios | Knowledge-work run, crash/restart at four points, 50-member/200-total scale, and 24→25 upgrade with an open scope are all `Unverified`. |
| SwarmBench scope | Mock model only; no distribution shift, no load/concurrency, no desktop rendering. Exemptions are explicit (rows 1, 6, 7). |
| Bench-only pytest quirk | On a machine with a local `hermes-agent` checkout, a bench-only run can fail row 10 with 404/500; the full suite and CI are unaffected (`docs/SWARMBENCH.md:13-19`). |
| 200 ms preflight | Production probe cap is enforced; the end-to-end assertion was relaxed to 500 ms on macOS after a 201.8 ms failure. |
| Module ceiling | Stated 1,100 lines, actual max 4,132; no remediation plan recorded. |
| Architecture doc | Inventory frozen at `cf2d47e` / v25; no v26 inventory. |

**Deferred by the plan and still out of scope:** distributed/multi-host swarms, hosted sync, remote
execution, inference-residency management, Board API `"v": 4`, and any "work that would only make sense
after v26" built behind flags.

---

## 10. What a consultant should scrutinise

In descending order of consequence:

1. **Whether "verified" means verified (P0 `VER-01`, P1 `VER-02/03/06`, `CTX-09`).** The bench proves the
   machinery runs; it cannot prove the verifier saw the change. This is the single finding that can make
   the product assert something untrue, and it survived v26. Demand a run where the verifier's `cwd` is
   the integrate tree and a combined-tree test is executed.
2. **Whether operator steering is delivered (P0 `CTX-05`).** The 20-message window/watermark mismatch is a
   small code defect with a large product consequence. Demand a test with >20 unread messages including an
   old steer.
3. **The gap between "green suite" and "wired feature" (30 `HALF_WIRED`).** The dominant defect class is a
   writer with no reader — exactly what unit tests miss. Treat `20 SOLID` as the trustworthy surface, not
   120 green rows.
4. **The module-size invariant breach (`pre_tool.py` 4,132 L) against a stated stop condition.** Either the
   invariant is real (then v26 should not have shipped) or it is aspirational (then the docs must say so).
   This is a governance credibility question, not a style one.
5. **The release docs last edited at 07:19 versus the 07:38 tag.** Five status blocks (README,
   SUPPORT-MATRIX, ROADMAP, CHANGELOG, the plan header) say "not tagged". Demand a post-tag docs commit
   that cites run `49066868054` and corrects the status lines.
6. **Changelog completeness for `v25.1`/`v25.2`.** Two waves of behaviour changes have no changelog entry;
   a consumer upgrading from `25.0.0` cannot tell what changed without reading the plan and the diff.
7. **Bench credibility under a mock model.** 15/15 is real for the mechanics, but no v26 report records a
   real-model lab run of the ten rows, and the docs' quoted cold-start range is stale relative to the
   artifacts. Demand the release-lab record before treating the metrics as production numbers.
8. **Evidence not in CI.** The 123-check Chromium suite, `check_tool_namespaces.py` (0 collisions) and the
   v25 `audit_score.py` gate are cited but not run by `.github/workflows/ci.yml`. They are local claims.
9. **Packaging edges.** No GitHub Release/marketplace listing; `notes.md` scratch in the tree; doctor
   receipt metadata says "CLI missing"; `v25.1`/`v25.2` untagged. None is fatal; together they say the
   release process is still manual.
10. **OS-02 expiry.** The exception is dated, not resolved; a non-FDA Mac checklist is owed and no CI row
    covers TCC-protected paths.

---

## 11. File and evidence gaps

| Gap | Consequence |
|---|---|
| No `docs/v26/release-notes.md`, completion record or post-tag status page | The only release note is the CHANGELOG entry, which describes Waves 3–4 only and says the release is untagged. |
| `docs/v26/AUTONOMIC-SWARM-PLAN.md` header and change log stop at Wave 2 | The plan reads as "planned" at the top and "implemented" in §4; no change-log row records Wave 3/4 completion or the tag. |
| No CHANGELOG entries for `25.1` / `25.2` | Two waves of behaviour changes are undocumented for changelog consumers. |
| `docs/ARCHITECTURE.md` inventory at `cf2d47e` (v25) | No v26 module map, LOC census or desktop module list; the "authoritative" label is stale. |
| Tag-run evidence (`49066868054`, `49066044671`) uncited | The best proof of the release is not linked anywhere in the repo. |
| SwarmBench records are CI artifacts only (14-day retention), not checked in | The ten records proving 10/10 and zero gaps will disappear; download them if the release is audited later. `SWARMBENCH_RECORD_DIR` exists but no archive path is committed. |
| No real-model / release-lab record for the ten rows in v26 docs | "Same shape as CI" is asserted, not evidenced. |
| No live Desktop mount or live gateway E2E record in this pass | Desktop is `Unverified`; gateway is process-level only. |
| Doctor receipt metadata (`hermes=CLI missing`) contradicts the job log (v1.0.3) | Any downstream consumer of `doctor-receipt.txt` gets a false negative. |
| v27 discovery docs committed at `35d678f` after the tag | The audit is frozen at `dfa85db`, so the tag is the audit base; branch HEAD is one docs commit ahead. |

---

## 12. Verdict

**v26.0 shipped the scope it planned and is correctly tagged.** All four waves landed; every capability
named in §3 exists in code with tests; the bench is 15/15 with ten records stamped at `dfa85db`
and empty gap lists; the tagged tree is green on all five CI jobs with `1330/21`, `1325/26`, `1324/27`;
install verifies `26.0.0` on three OSes; the doctor registers 9 tools/18 hooks; the desktop bundle is
reproducible byte-for-byte and syntax-checked. The tag is annotated and pushed.

**It is not "done" in the sense the plan's design principle claims.** The v27 audit found two P0s that
let the system verify the wrong tree and drop operator steers, plus a verification cluster that the bench
does not exercise. The release docs are frozen one tag behind, the module ceiling is breached, and the
distribution story is still "checkout the tag". A consultant should treat `v26.0.0` as a **credible,
well-instrumented engineering milestone** and as **not yet a trustworthy verification product** — and
should sequence `VER-01` and `CTX-05` before any v27 capability work.

---

## 13. Sources

- Plan: [`docs/v26/AUTONOMIC-SWARM-PLAN.md`](../v26/AUTONOMIC-SWARM-PLAN.md), [`docs/v26/README.md`](../v26/README.md)
- Bench: [`docs/SWARMBENCH.md`](../SWARMBENCH.md)
- Roadmap and constraints: [`docs/ROADMAP.md`](../ROADMAP.md)
- Changelog: [`CHANGELOG.md`](../../CHANGELOG.md)
- Support/limits: [`docs/SUPPORT-MATRIX.md`](../SUPPORT-MATRIX.md), [`docs/v25/release-gate.md`](../v25/release-gate.md),
  [`docs/v25/os02-tcc-exception.md`](../v25/os02-tcc-exception.md)
- v27 discovery: [`docs/v27-discovery/00-executive-summary.md`](../v27-discovery/00-executive-summary.md),
  [`summary-scorecard.json`](../v27-discovery/summary-scorecard.json)
- Git: tags `v25.0.0` (`28479eb` → `d13d2d5`) and `v26.0.0` (`c1901c1e` → `dfa85db`);
  `git diff --stat d13d2d5 dfa85db`
- CI: runs `48961535052`, `48985019000`, `48994114000`, `49000572842`, `49027464959`, `49028398723`,
  `49063519352`, `49066044671`, `49066868054` (conclusions and `headSha` re-read via the GitHub API;
  tag-run counts read from the job logs and `ci-receipt.txt`)
- Bench artifacts: run `49066868054` → `swarmbench-records-windows-latest-py3.11` (ten records, all
  `commit=dfa85db…`, `gaps=[]`)
