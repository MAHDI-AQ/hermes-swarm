# v28 implementation log

The only place where v28 work is recorded. A row is filled from a command that ran in this tree, or it
stays empty. **No row may claim a status this file cannot support with a command, a commit and a CI run
id.**

## The sequential rule

**No wave starts until the previous wave's landing commit has its own pushed green CI run.** The order is
fixed — `Wave 28.0` → `Wave 28.23`, one wave per landing commit, never two waves in one unverified commit.
Under the original sequential rule a wave's row is complete only when the CI cell names the run that
measured **that exact SHA**; a tree that is green locally but unpushed is `in progress`, never `done`.
The post-release reconciliation note below records which `0.28.0` waves actually met that (own pushed
run) and which are `done` as landed capability measured transitively by R1.

Plan and invariants: [`README.md`](README.md) · [`V28-MASTER-PLAN.md`](V28-MASTER-PLAN.md) ·
[`docs/ROADMAP.md`](../ROADMAP.md).

## Wave status

`Status` is one of `not started` (no work in this tree), `in progress`, `blocked` (the same cell names the
blocker and the next action), `done`. `Commit`, `CI run` and `Tests` are `—` until a wave produces them;
files that appear in the working tree without an evidence row do not change a status.

**Post-release reconciliation (`0.28.0`).** Every wave row below is `done` as **landed capability**.
The rows distinguish that from **own-SHA CI measured**: waves with a pushed green run at their landing
or integration head name it; the remaining waves were verified locally and are measured transitively
by the pushed 8/8-green release CI run `50055656162` at R1 (`405e468`), and their CI cell says so.
The sequential "own pushed green run before the next wave starts" rule was honored at the
integration heads listed below and at R1, not per wave; the plan's twelve-item sign-off checklist
stays unticked (one of four planned live labs ran, marketplace 34/36 with no catalog PR).

| Wave | Scope | Status | Commit | CI run | Tests | Notes |
|---|---|---|---|---|---|---|
| **28.0** | `v27.0.0` residual closure: live `MOD-05` `child_turn` caller, `FRIC-03/04/05/07`, `TOOL-06` dev-server daemon reaping on leased ports, `OBS-09` metric write sites, local Python 3.11–3.14 zero-deselect `pytest -n auto`, and CI truth gates | done | `d46ab78` (landing) + `ef773d4`, `37bc57c`, `c163f11`, `63c94f7` (CI-driven fixes) | [run 49234907483](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/49234907483) at `63c94f7`, 8/8 jobs success — the wave's landing commit is the first of its five commits | `python -m pytest packages/plugin/tests -q` → `1713 passed, 17 skipped in 562.51s` (Windows, Python 3.14.9, no `--deselect`, no `--basetemp`); CI at `63c94f7`: ubuntu 3.11 `1701 passed, 29 skipped`, 3.13 `1701 passed, 29 skipped`, 3.14 `1701 passed, 29 skipped`, macos 3.11 `1702 passed, 28 skipped`, windows 3.11 `1709 passed, 21 skipped` | First wave; started from the `v27.0.0` tag at `5aad76d` plus the post-tag documentation commits (`d1bdff5`). No local `-n auto`/3.11–3.13 claim: this host has no `xdist` and no 3.11–3.13 environment with the plugin's dependencies, which is why those legs are the CI matrix's job and why the matrix is now blocking on them. |
| **28.1** | Official Hermes Plugin SDK foundation: manifest v2, `hermes_yaml`, `open_persistence_reader`, `ctx.register_session_env`, `resolve_agent_cwd`, `conversation_id` bindings, zero core/`Popen` monkeypatching, Catalog Rules 6/8/9/11/12 | done | `ba49c35` (landing; this documentation commit follows it) | no own pushed run; measured transitively by release CI run [50055656162](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/50055656162) at R1 `405e468` | `python -m pytest packages/plugin/tests -q` -> `1707 passed, 18 skipped, 26 failed in 512.37s` (Windows, Python 3.14.9, no `--deselect`, no `--basetemp`); Python 3.11.15 leg in *Wave evidence*; `node packages/desktop/tests/surface.test.mjs` -> `ALL CHECKS PASSED` | Two halves, two test files (`test_v28_01a_sdk_foundation.py` = 28.1A, `test_v28_01_sdk_foundation.py` = 28.1B). All 26 local failures reproduce on a HEAD-only worktree in this same host; the one wave-caused failure (stale `§2` inventory) is fixed. `provides_locales` and the installer-only `provides_commands`/`provides_skills` keys are deferred/deliberate - see *Wave evidence*. |
| **28.2** | Lean companion ecosystem bridges: `rarf/hermes-quota-plugin` quota cache and paused-timer automatic wake, `NousResearch/advanced-delegation` route/profile reuse, `ctx.llm` micro-calls, worktree-clamped `agent.acp_client`, `15%` `@verifier` budget reserve | done | `9951340` (landing; this documentation commit follows it) | no own pushed run; measured transitively by release CI run [50055656162](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/50055656162) at R1 `405e468` | `python -m pytest packages/plugin/tests -q` -> `1731 passed, 18 skipped, 27 failed, 2 errors in 420.29s` (Windows, Python 3.11.15, no `--deselect`, no `--basetemp`); new wave tests on Python 3.14.9 -> `35 passed`; `node packages/desktop/tests/surface.test.mjs` -> `ALL CHECKS PASSED`; `node packages/desktop/tests/browser_verify.mjs` -> `ALL BROWSER VERIFICATION CHECKS PASSED` (zero console/page errors) | Two halves, two test files (`test_v28_02a_quota_budget.py` = 28.2A, `test_v28_02b_delegation_acp.py` = 28.2B). Legacy `DelegationProvider` is opt-in only (default off, `delegation_provider_opt_in: false`) so `advanced-delegation` owns delegation routing. Failure set is a strict subset of HEAD's (zero wave-caused failures after fixes); stale `§2` inventory regenerated last. |
| **28.3** | `.swarm/` project architecture, 3-layer config cascade (`Global → Project → Run`) with mtime hot-reload, folderless "Topic Spaces", Ghost Mode leaving zero files in `project_root` | done | `794c6cd` (landing; this documentation commit follows it) | no own pushed run; measured transitively by release CI run [50055656162](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/50055656162) at R1 `405e468` | `python -m pytest packages/plugin/tests -q` -> `1740 passed, 18 skipped, 27 failed, 2 errors in 439.14s` (Windows, Python 3.11.15, no `--deselect`, no `--basetemp`); new wave tests -> `9 passed` (Python 3.11.15); `scripts/verify_doc_truth.py` -> `doc truth: OK` | Six new `_spaces/*.py` modules plus `test_v28_03_spaces_and_cascade.py`; `space_bindings` is an additive `CREATE TABLE IF NOT EXISTS` table in `session_lineage.db` at unchanged `LINEAGE_SCHEMA_VERSION = 2`. All 29 failure entries reproduce at `86df2f0` in this environment (zero wave-caused failures); stale `§2` inventory regenerated last. |
| **28.4** | 3-tier file-backed cognitive brain and lease fold-up: single-writer `NORTH_STAR.md` / `PLAN.json`+`FOCUS.md` / `workstreams/<ws>/` / `leases/<step>/`, stateless helpers, zero dead lease directories after `scope_close` | done | `3c75d89` (landing) + `7eaad89`, `4c5e4ff` (docs) | [run 49422655154](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/49422655154) — 8/8 jobs green (measured `4c5e4ff`) | `python -m pytest packages/plugin/tests -q` -> `1758 passed, 18 skipped, 27 failed, 2 errors in 451.44s` (Windows, Python 3.11.15, no `--deselect`, no `--basetemp`); new wave tests -> `18 passed` (Python 3.11.15); `scripts/verify_doc_truth.py` -> `doc truth: OK` | Five new `_brain/*.py` modules plus two test files; scope open/close, spawn/child_turn/wake_steer lease env, submit fold-up, projection and Desktop Brain row wired; no schema or version change. Legacy failures are host-environment only (ruamel, MSYS `0xC0000022`, temp-dir ACL); zero wave-caused failures after fixing the missing-root guard, sibling-root precedence, and `.swarm` metadata-aware undo assertions. |
| **28.5** | Long-horizon focus and anti-drift: recency-window goal recitation, shift-handover rituals (`HANDOVER.md` + `ledger.json`), zero-progress spin detection, `0 = unlimited` on every threshold, zero command-count blocks on productive SSH work | done | `c4e0832` (landing; this documentation commit follows it) | no own pushed run; measured transitively by release CI run [50055656162](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/50055656162) at R1 `405e468` | `python -m pytest packages/plugin/tests -q` -> `1767 passed, 18 skipped, 27 failed, 1 warning, 2 errors in 477.24s` (Windows, Python 3.11.15, no `--deselect`, no `--basetemp`); new wave tests -> `9 passed` (Python 3.11.15); `scripts/verify_doc_truth.py` -> `doc truth: OK` | Three new `_brain/*.py` modules plus `test_v28_05_recitation_and_handover.py`; recitation pulses, spill/compaction triggers, shift handovers and deterministic shift-start packet, identical-tuple spin breaker, checklist early-victory gate; no schema or version change. All 27 legacy failures and 2 errors reproduce at `4ff0cb9`; zero wave-caused failures after fixing auto-seed objective matching and skipping the shift-start packet on `/swarm` slash turns. |
| **28.6** | Dual human interaction modes (`pyramid` default, `room` opt-in), Primary concierge, `/swarm help`/`suggest`/`init`/`dry-run` via `ctx.ask_choice`, `hive_scope(action='capabilities')` | done | `f892e7d` (landing; this documentation commit follows it) | no own pushed run; measured transitively by release CI run [50055656162](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/50055656162) at R1 `405e468` | `python -m pytest packages/plugin/tests -q` -> `1789 passed, 18 skipped, 28 failed, 1 warning, 2 errors in 490.26s` (Windows, Python 3.11.15, no `--deselect`, no `--basetemp`; pre-`§2` regeneration — `test_doc_truth_gate_is_true_on_this_tree` passes after the regeneration, leaving the 27 host-baseline failures); new wave tests -> `23 passed`; `node packages/desktop/build.mjs` -> rebuilt v27.0.0; surface/wave4c/browser checks -> `ALL CHECKS PASSED`; `scripts/verify_doc_truth.py` -> `doc truth: OK` | New `_policies/feature_catalog.py` + `test_v28_06a_interaction_modes.py`/`test_v28_06b_help_qol.py`; config parity (`_RUNTIME_CONFIG_DEFAULTS` + `_hooks/config.py`), `hive_scope` schema `capabilities`/`intent`, `busy_policy="dispatch"` registration, pre-LLM directive gating; no version/schema-DDL change. Dashboard room mode lacks `project_root` resolution (residual). |
| **28.7** | Board 2.0: inter-agent `@mention` bus, zero-wake `cc:`, mid-turn `⚠️ discovery_alert` steer, collapsed side huddles, zero-token reactions, 100% `BoardCard` UI preserved | done | `72c2732` (landing; this documentation commit follows it) | no own pushed run; measured transitively by release CI run [50055656162](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/50055656162) at R1 `405e468` | `python -m pytest packages/plugin/tests -q` -> `1805 passed, 18 skipped, 28 failed, 1 warning, 2 errors in 548.77s` (Windows, Python 3.11.15, no `--deselect`, no `--basetemp`; pre-`§2` regeneration — `test_doc_truth_gate_is_true_on_this_tree` passes after the regeneration, leaving the 27 host-baseline failures); new wave tests -> `16 passed`; `node packages/desktop/build.mjs` -> rebuilt v27.0.0; surface/wave4c/browser checks -> `ALL CHECKS PASSED`; `scripts/verify_doc_truth.py` -> `doc truth: OK` | Additive schema v10 (`message_reactions` + Board 2.0 `messages` columns/indexes), mention/cc action-vs-FYI wake, `ping`/`handoff`/`contract`/`discovery_alert` intents, scoped channels and workstream auto-subscriptions, 2-agent huddles with `huddle_max_turns` (default 4, `0` unlimited), reactions + Posted/Delivered/Acted delivery state, reaction-only watermark/slice invalidation, `/swarm wrap` helper + command, Mission Control Board 2.0 UI. `LINEAGE_SCHEMA_VERSION` stays 2; no version bump. |
| **28.8** | Orchestration 2.0: coupling-aware scaling, first-class workstreams, contracts, Open Bounty racing, shared Turn-0 context pack, `@chore` pit crew, partial harvest | done | `c8314b3` (merge of pod `95069cb`; helper fixes `5f48c12`, `afa1c30`) | no own pushed run; measured transitively by release CI run [50055656162](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/50055656162) at R1 `405e468` | `python -m pytest packages/plugin/tests/test_v28_08_orchestration_v2.py -q` -> `14 passed` (Python 3.11.15); desktop `build.mjs` -> 29 modules, `node --check OK`; `surface.test.mjs` / `wave4c.test.mjs` / `browser_verify.mjs` -> all passed | Additive schema v11 `workstreams` (24 tables in `ALL_TABLES`); `_bus/workstreams.py`, `_bus/profiles.py`, `_protocols/bounty_board.py`, `_runner/shared_context.py`, `_runner/chore_crew.py`, `_board/workstreams.py`; wired into `commands.py` (`/swarm land --workstream`, `/swarm chore`), `outer_loop.py` (bounty completion + post-wave chore sweep), `work_packet.py` (shared context pack), board projection/watermarks, `routes_write.py`, and the desktop Overview workstreams panel. Deferred: contract/bounty command surfaces beyond the harness and live-lab evidence. |
| **28.9** | The 12 canonical industry orchestration topologies over one graph runtime, `CriticalSteps` and `parallel_speedup_factor` telemetry | done | `482bd08` (merge of pod `287cc6a`, 28.9A) + `0dd0fb6` (merge of pod `a3ec9de`, 28.9B) | no own pushed run; measured transitively by release CI run [50055656162](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/50055656162) at R1 `405e468` | `python -m pytest packages/plugin/tests/test_v28_09a_topologies.py packages/plugin/tests/test_v28_09b_topologies_wiring.py -q` -> `112 passed` (Python 3.11.15) | `_protocols/topologies.py` (12 canonical topologies + `CriticalSteps`/`parallel_speedup_factor`) and `_protocols/magentic_ledger.py`; wired into `_runner/outer_loop.py` topology selection/telemetry, `_board/graph_timeline.py`, `/swarm --mode` in `commands.py`, and desktop Overview chrome (`07a-overview-chrome.js`). Deferred: live-lab real-model proof across all 12 topologies. |
| **28.10** | Dynamic role casting over 5 safe skeletons, universal `.swarm/workflows/*.yaml` runner extending `v27` `TOPO-10`, commit-before-read `blind_round` and protected minority dissent | done | `7cf4a5a` (merge of pod `45445e1`) | no own pushed run; measured transitively by release CI run [50055656162](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/50055656162) at R1 `405e468` | `python -m pytest packages/plugin/tests/test_v28_10a_casting_workflows.py -q` -> `11 passed` (Python 3.11.15) | Additive `reviews` columns (`blind_round`, `protected_dissent`, `commitments_json`, `dissents_json`) carried into final schema v12; `_protocols/casting.py` (5 immutable skeletons), `workflow_engine.py`, `dissent_guard.py`; extended `_bus/reviews.py`, `_bus/steps_dag.py`, `_tools/scope_lifecycle.py`. Deferred: runner/CLI/desktop surfaces for `.swarm/workflows/*.yaml`, casting personas and blind-round dissent receipts (`workflow_engine`/`dissent_guard` are exported cores today). |
| **28.11** | Universal 4-posture verification, co-evolving rubrics, `anti_slop` + `/swarm learn-voice`, `forensics`, `prose_math`, pure-stdlib `.xlsx`/`.docx`/`.pptx` file auditor | done | `5930574` (merge of pod `94a4d04`) | no own pushed run; measured transitively by release CI run [50055656162](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/50055656162) at R1 `405e468` | `python -m pytest packages/plugin/tests/test_v28_11a_verification_docs.py -q` -> `28 passed` (Python 3.11.15) | `_oracles/postures.py`, `rubric_gen.py`, `anti_slop.py`, `forensics.py`, `prose_math.py`, `doc_file_auditor.py`, `_spaces/voice_distiller.py`; the six oracles are registered through `_oracles/builtins.py`. Deferred: `/swarm learn-voice` CLI and the command/tool/UI surfaces for postures, rubrics and forensics cards. |
| **28.12** | Software engineering core, Direct-SSH remote devbox mode (`(ssh_host, remote_relpath)` claims, `ControlMaster` opts, remote `evidence_cmd`), and CI/DevOps enforcers (Red-first TDD, IaC-to-Outbox, port-leased Compose teardown) | done | `9a1e204` (merge of pod `6e8f030`) | no own pushed run; measured transitively by release CI run [50055656162](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/50055656162) at R1 `405e468` | `python -m pytest packages/plugin/tests/test_v28_12a_se_ssh_devops.py -q` -> `10 passed` (Python 3.11.15) | New `_devops/` (`ssh_devbox.py`, `iac_guard.py`, `container_lease.py`) and `_se/` (`symbol_graph.py`, `tdd_gate.py`, `pr_autopilot.py`) cores plus seven `skills/swarm/workflows/*.yaml` recipes. Deferred: command/tool/hook wiring for the SSH devbox loop, TDD/PR autopilot gates and the Docker/IaC lease surfaces. |
| **28.13** | Compiled `.swarm/wiki/` institutional memory, `taste.md`, metacognitive self-healing (contradiction alerts, extract cache, mid-flight recruitment, orthogonal pivot, silent apprentice) | done | `4b7999e` (merge of pod `3ae5b03`) | no own pushed run; measured transitively by release CI run [50055656162](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/50055656162) at R1 `405e468` | `python -m pytest packages/plugin/tests/test_v28_13a_wiki_selfhealing.py -q` -> `15 passed` (Python 3.11.15) | `_spaces/wiki.py` (locked seven-page `.swarm/wiki/`, `taste.md`) and `_spaces/apprentice.py` (contradiction alerts, extract cache, recruitment, orthogonal pivot, silent apprentice), exported from `_spaces/__init__.py`. Deferred: wiring into `_runner/outer_loop.py`, `_bus/autonomic.py`, commands and desktop surfaces. |
| **28.14** | Memory security: `ASI06` origin trust tiers blocking untrusted-external data from durable memory, `.swarmpack` / `.swarm/tools/*` quarantine (`ASI04`), pre-flight cost shield | done | `dc4e8bf` (merge of pod `33e8130`) | no own pushed run; measured transitively by release CI run [50055656162](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/50055656162) at R1 `405e468` | `python -m pytest packages/plugin/tests/test_v28_14a_asi06_security.py -q` -> `8 passed` (Python 3.11.15) | `_bus/memory_artifacts.py` trust tiers/fencing, `_spaces/wiki.py` behavioral-write guards, `_spaces/packs.py` scanner/quarantine/approval, `playbooks.py` untrusted-rule quarantine, `_hooks/telemetry_budget.py` pre-flight cost projection + confirm prompt. Deferred: `preflight_spend_shield` launch-hook wiring and `/swarm` pack-approval/trust surfaces. |
| **28.15** | Anti-entropy and anti-literalism: typo canonicalizer, utterance-horizon guard, keyed-slot compaction, close-time repo litter janitor, reversible `/swarm hygiene` doctor | done | `03643a4` (merge of pod `8ffe85b`) | no own pushed run; measured transitively by release CI run [50055656162](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/50055656162) at R1 `405e468` | `python -m pytest packages/plugin/tests/test_v28_15a_hygiene_core.py -q` -> `11 passed` (Python 3.11.15) | New `_hygiene/` package (`canonicalizer.py`, `horizon_filter.py`, `budget_compactor.py`, `repo_janitor.py`, `health_doctor.py`, `ref_fsck.py`) exported from `_hygiene/__init__.py`. Deferred: `/swarm hygiene` command, close-time janitor hook and live memory-guard wiring. |
| **28.16** | "The Steward Guild": 6 specialized `@warden`-governed RSI roles off the critical path, `<= 3%` budget, 3-run canary auto-revert | done | `b067490` (merge of pod `332a5e0`; schema v12) | no own pushed run; measured transitively by release CI run [50055656162](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/50055656162) at R1 `405e468` | `python -m pytest packages/plugin/tests/test_v28_16a_steward_guild_rsi.py -q` -> `14 passed` (Python 3.11.15) | Schema v12 (`11 -> 12`): `rsi_mutations` canary ledger (`25` tables in `ALL_TABLES`); six steward profiles in `_policies/profiles.py` and `_stewards/*` (`warden`, `canary_ledger`, `fault_locator`, `dispatcher`, six stewards), `<= 3%` budget share and 3-run canary auto-revert. Deferred: scope-close/plugin-hook registration for `dispatcher` and CLI/desktop surfaces for steward proposals. |
| **28.17** | `SkillsBench` skill engineering: `L3` executable standard, surgical top-2 routing, `/swarm crystallize`, paired ablation evaluator `/swarm eval` | done | `9061b65` (merge of pod `1852d24`; YAML-order fix `5f48c12`) | no own pushed run; measured transitively by release CI run [50055656162](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/50055656162) at R1 `405e468` | `python -m pytest packages/plugin/tests/test_v28_17a_skillsbench_eval.py -q` -> `15 passed, 1 failed` (Python 3.11.15; the lone failure is the host-only MSYS `NtCreateDirectoryObject` `evidence_cmd` shell probe) | `_spaces/crystallizer.py` (`L3` linter/export), `_spaces/skill_router.py` (top-N routing, used by `paired_eval`), `_oracles/paired_eval.py` (paired skill/mode ablation receipts + promotion gate). Deferred: `/swarm crystallize` and `/swarm eval` commands, tool/hook wiring and skill UI. |
| **28.18** | Agent experience `AX v2`: 6 seat packet composers, compaction-proof active seat capsule, 1-turn compound `hive_submit`, tools `v2`, `ctx.register_skill` skills `v2`, middleware/hooks `v2`, log distillation | done | `84cc8a7` (merge of pod `0765d14`, 28.18A) + `80fa5c3` (merge of `a28809f`, 28.18B) | [run 49936261340](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/49936261340) at `2b830a2`, 8/8 jobs success (the run measuring the 28.18B/19 integration docs head) | `python -m pytest packages/plugin/tests/test_v28_18a_ax_tools_v2.py packages/plugin/tests/test_v28_18b_middleware_skills.py -q` -> `18 passed` (Python 3.11.15) | 28.18A: six seat packet composers + Active Seat Capsule (`_runner/packets/*`, `work_packet.py`), compound 1-turn `hive_submit`, `hive_task(action='request_helper')`, Loose-In v2 coercion and `fix_example` JSON errors, seat micro-schemas keeping exactly 9 tools. 28.18B: `_hooks/middleware.py` `tool_request` middleware (pre-guardrail path virtualization into the worktree, role-as-tool repair to `hive_spawn`, bounded `middleware_trace`), Outbox staging of mutating IaC terminal calls with pre-tool fallback, `>12 KB -> <=3 KB` terminal log distillation spill, read-only namespaced `ctx.register_skill` skills v2 with 10 reference cards, and post-compaction Active Seat Capsule restore. Deferred: CLI/desktop surfaces for middleware/outbox/skills and a visual Outbox tray (Wave 28.20). |
| **28.19** | DeepSeek / `RadixAttention` cross-agent 3-strata prefix-tree KV-cache optimization, `cross_agent_prefix_share_pct` and `prefill_tokens_saved` telemetry | done | `4f0f76a` (merge of pod `60b4134`) | [run 49936261340](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/49936261340) at `2b830a2`, 8/8 jobs success (the run measuring the 28.18B/19 integration docs head) | `python -m pytest packages/plugin/tests/test_v28_19_radix_prefix_caching.py -q` -> `7 passed` (Python 3.11.15) | `_runner/packets/radix.py` three-strata prefix (`Stratum 0` canonical tool-schema + fixed base system, `Stratum 1` shared PINNED/NORTH_STAR/Turn-0 pack free of volatile bytes, `Stratum 2` agent tail; 16 heterogeneous agents share `>= 90%` prefix chars), `schemas.py` canonical schema JSON/digest (`RADIX_SCHEMA_VERSION = 1`), provider-gated sticky scope cache-affinity hint in `_runner/hermes_bridge.py`, warm-teammate preference inside the cache TTL in `_runner/wake_steer.py`, prefix telemetry in `_board/telemetry_shared.py` and desktop `05a-telemetry-hud.js`. No DDL: schema stays v12 / `25` tables. Deferred: live provider/model prefix-cache execution and backend-measured latency/token savings (affinity is provider-gated, telemetry is locally observed), plus CLI surfaces for prefix telemetry. |
| **28.20** | Zero-fatigue review UX: anti-gold-plating gate, 🔴/🟡/🟢 attention-zone receipt, interactive diff workbench, visual outbox staging tray, `/swarm undo --external` | done | `61b1ff2` (merge of pod `11bd802`; integration `e6ae282`, `fe58088`) | [run 49960243374](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/49960243374) at `76d9230`, 8/8 jobs success (the run measuring the 28.20/28.21 integration docs head) | `python -m pytest packages/plugin/tests/test_v28_20_review_ux_and_outbox.py -q` -> `9 passed` (Python 3.11.15) | Anti-gold-plating gate and attention zones in `_bus/verification.py`, inline review/edit + outbox actions + external undo in `_bus/governance.py` and `dashboard/routes_write.py`, receipt grouping in `_tools/scope_lifecycle.py`, and desktop review/outbox surfaces in `04-markdown.js`, `07f-reversibility.js`, `11-panel.js`, `18-outbox.js`. Deferred: the desktop `POST /artifact/inline-edit` caller is backed by the owner-authenticated `/say` `inline_edit` action, but the standalone inline-edit route is not mounted in `plugin_api.py`; CLI surface wiring landed in the surface-wiring merge `a473add` (see *Surface wiring*). |
| **28.21** | Native single-user surfaces: standalone `GET /ui`, gateway buttons, 8-hook `Hermes Kanban`, `/blueprint` watchtowers, sandbox bursting, cross-profile repo locks, `en`/`ar` RTL locales, keyboard `a11y` | done | `3edaffc` (merge of pod `7494e95`, 28.21A) + `3b2a185` (merge of pod `341b22d`, 28.21B; integration `e6ae282`, `fe58088`) | [run 49960243374](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/49960243374) at `76d9230`, 8/8 jobs success (the run measuring the 28.20/28.21 integration docs head) | `python -m pytest packages/plugin/tests/test_v28_21a_native_surfaces.py tests/test_v28_21b_ui.py -q` -> `15 passed, 1 skipped` (Python 3.11.15; skip: hermes-agent cron blueprint catalog not importable locally); desktop bundle build + surface/wave4c/browser checks -> `ALL CHECKS PASSED` | 28.21A: authenticated `GET /ui` shell (`dashboard/standalone_ui.py`), scoped messaging cards, 8-hook Kanban sync, sandbox burst backends, cross-profile repo lock, RPC/CLI wiring (`__init__.py`), `en`/`ar` RTL locale packs and installer parity. 28.21B: standalone `/ui` mount, lazy tabs, keyboard a11y, live settings reload and EN/AR RTL UI in `packages/desktop/src/*`. Integration fix `fe58088` adds the `sandbox_backend`/`cross_profile_repo_lock` config defaults/choices and feature-catalog entries. Known note: locale packs parse with 24 matching keys per locale, but a host-side locale key warning remains to reconcile; CLI surface wiring landed in the surface-wiring merge `a473add` (see *Surface wiring*). |
| **Surface** | Surface wiring: deferred CLI verbs (`/swarm split`, `watch-pr`, `save-workflow`, `hygiene`, `learn-voice`, `crystallize`, `eval`, `onboard`, `import-memory`, `evolution`, `/swarm undo --external`) and `hive_review(action='commit')` + Round-2 flip justification | done | `a473add` (merge of `c3a292b`, wave/surface-wiring) + `c46adba` (schema `commit` enum) | this docs head (pushed with this commit; docs-head CI run measures `a473add` + `c46adba` as ancestors) | `python -m pytest packages/plugin/tests/test_v28_surface_wiring.py -q` -> `9 passed`; focused wave + schema tests -> `89 passed, 1 skipped` (Python `3.11.15`); `surface.test.mjs` / `wave4c.test.mjs` / `browser_verify.mjs` -> all passed | Merged `wave/surface-wiring` (`c3a292b`) with `--no-ff`, zero conflicts; branch preserved, `master` and tags untouched. `hive_review` schema enum now advertises `commit` and the cold-chat diet action contract stays in lockstep. |
| **28.22** | Hermes Marketplace validation and packaging compliance: `verify_doc_truth.py`, `check_tool_namespaces.py --theirs`, `hermes plugins doctor --ci`, `hermes plugins validate --install-deps`, catalog entry | done | `94e9755` (merge of pod `be8394e`) | no own pushed run; measured transitively by release CI run [50055656162](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/50055656162) at R1 `405e468` | `python -m pytest packages/plugin/tests/test_v28_22_marketplace_compliance.py -q` -> `12 passed, 1 skipped` (Python 3.11.15; skip: no `hermes` CLI on the test PATH — the live doctor/validate gates run blocking in CI `host-doctor`) | Manifest declares `provides_middleware: [tool_request]`; catalog admission draft `docs/v28/plugin-catalog-entry.yaml`; blocking `doctor --ci` / `validate --install-deps` and 3-OS clean-profile lifecycle in `.github/workflows/ci.yml`; `scripts/install.py --lifecycle`; `docs/MARKETPLACE-CHECKLIST.md` 36 rows (`33 PASS`, `3 UNVERIFIED`: rows 30, 32 and 33; row 32 is pending the `v0.28.0` tag). |
| **28.23** | Starter `.swarmpack` gallery (12 editable packs), `SwarmBench v28` (46 E2E scenarios), multi-domain live lab, annotated `v28.0.0` tag and catalog admission | done | `056573b` (merge of pod `243306c`, 28.23A packs only) + `3a7876f` / `52fc09e` (28.23B registry/MAX_SCENARIO/receipt integration and CI harness fixes; scenario merges `73922fb`, `07d4e32`, `5b39343`, `58bae04`) | no own pushed run; measured transitively by release CI run [50055656162](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/50055656162) at R1 `405e468` | `python -m pytest packages/plugin/tests/test_v28_23a_packs_gallery.py -q` -> `8 passed` (Python 3.11.15); see **28.23B** row for the 46-row SwarmBench and live-lab evidence | 28.23A ships the 12 editable gallery packs under `packages/plugin/packs/` plus `packs/README.md` and the gallery tests. 28.23B ships SwarmBench rows 16–46 registered for the full 46-row suite (`docs/v28/receipts/`, 46/46 PASS) and the real-model WSL live-lab report (`docs/v28/live-lab-report.md`, **PASS** on `ee0167b` after the fix waves). **Release `0.28.0`:** version lockstep integrated in release commit R1 on `v28-master`, live-lab **PASS**, annotated tag `v0.28.0` and GitHub Release `v0.28.0` cut at R1; catalog admission remains open. |
| **28.23B** | `SwarmBench v28` 46-scenario registry (`s16`–`s46`), `MAX_SCENARIO = 46`, v28 receipt archive, real-model WSL live lab (PASS gate) | done | `3a7876f` (integration commit on `v28-master`) + `52fc09e` (CI-only harness fixes) + live-lab fixes `3c918e7` (live-fix1 `354a317`), `57eceb6` (live-fix2 `014aa61`); bench-pod merges `73922fb`, `07d4e32`, `5b39343`, `58bae04` | no own pushed run; measured transitively by release CI run [50055656162](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/50055656162) at R1 `405e468` | `python packages/plugin/tests/swarmbench/runner.py --receipts docs/v28/receipts --tag v28.23b-46` -> **46/46 PASS, 0 production gaps** (`swarmbench-v28.23b-46-3a7876f.json`); `python -m pytest packages/plugin/tests/test_v28_23b_rows_16_25.py packages/plugin/tests/test_v28_23b_rows_26_36.py packages/plugin/tests/test_v28_23b_rows_37_46.py -q` -> `37 passed` (Python 3.11.15) | All 46 rows registered in `scenarios/__init__.py`; `MAX_SCENARIO = 46`; receipt/redaction/plan-row/wave tests updated for 46 rows. Test-harness fixes: row 15 ignores host `tools.*` desktop tool modules loaded by the Hermes registry; row 32 fixture id `task-1` -> `job-1` to avoid the `sk-` provider-literal false positive; CI run `49993847699` exposed three Linux/macOS-only failures, fixed in `52fc09e` (redactor handles POSIX paths after JSON-escaped newlines; row 16 clears the process-global first-edit LRU for its deterministic scope/step before asserting). **Live lab:** `docs/v28/live-lab-report.md` is **PASS** — persistent gateway + attached owner client: seat-to-scope binding with zero `no_scope` errors, builder and verifier steps done, verifier independent PASS, coordinator resumed after seat progress, scope closed `verified=true`, deliverable hash-matched. Live-fix1/2 (`3c918e7`, `57eceb6`) fixed the earlier FAIL defects; the host gateway idle boundary remains an advisory-lease limitation (see *Integration verification (live-lab fix waves)*). **Release `0.28.0`:** version lockstep integrated in release commit R1 (version `0.28.0`; catalog `sha` pinned to R1 in R2); annotated tag `v0.28.0` and GitHub Release `v0.28.0` cut at R1; catalog admission remains open. |

## How a row is filled

- **Commit** — the wave's landing commit SHA on `v28-master`. A wave split into segments records the
  segment SHAs in the same cell and the wave rows in *Wave evidence* below.
- **CI run** — the run id / URL, the jobs that ran and their conclusion, for the SHA in the previous
  cell. `no own pushed run` for waves measured transitively by the release CI run `50055656162` at R1
  (`405e468`); the earlier `local only` cells were reconciled post-release.
- **Tests** — the exact command and its result line (`N passed, M skipped`, or
  `node packages/desktop/tests/surface.test.mjs` → `ALL CHECKS PASSED`). A claimed test with no command in
  the cell is not evidence.
- **Status** — `done` only when the wave's exit conditions in the plan each have a line in *Wave
  evidence* below **and** the landing commit's own run is green.

## Wave evidence

### Wave 28.0 — `v27.0.0` residual closure, harness and CI truth gates

One landing commit on `v28-master`. The wave lives in two halves of one file —
`packages/plugin/tests/test_v28_00_v27_residuals.py`: **Part B** (the first twelve cases) makes the suite
and the gates tell the truth about themselves (`HARN-01/02`, `CI-01`, `DOC-01`), **Part A** wires the
deferred v27 turn-loop, daemon and metric items (`MOD-05`, `FRIC-03/04/05/07`, `TOOL-06`, `OBS-09`).

- [x] `MOD-05` — a `ContextWindowExceeded` turn is parked for compaction or a step split and never burns
      `step.attempt`; the live caller is `_runner/child_turn._submit_persistent_child_turn` →
      `context_overflow_recovery` → `_pause_for_context_overflow` (`test_mod05_*`, 3 cases).
- [x] `FRIC-04` — `hive_submit`'s evidence rejection and `_on_pre_verify` share one **turn-scoped**
      one-shot arm: the arm records the turn marker that was live when it was set and is dropped when the
      turn changes, so it suppresses only a duplicate nag in the same turn. The per-turn LRU key carries
      the same marker, so two turns that share a step attempt are no longer conflated
      (`test_fric04_arm_never_outlives_the_turn_that_armed_it`;
      `test_v23_production_hardening.py::test_v23_c4_reg_pre_verify_sqlite_only_and_retry_persistence`).
- [x] `FRIC-03` — a landed workspace write resets the loop-entropy failure streak for its own sessions
      only (`test_fric03_workspace_write_resets_the_loop_entropy_streak`).
- [x] `FRIC-05` — the 30-phrase natural opt-in corpus arms on launch phrasings and never on hyphenated
      package ids (`test_fric05_*`, 2 cases).
- [x] `FRIC-07` — 1.5s cross-sender coordinator wake coalescing that keeps `CTX-05`; priority directives
      are never swallowed (`test_fric07_*`, 3 cases).
- [x] `TOOL-06` — the dev server holding a lane's leased ports is reaped **before** the lease is released,
      at retire and at scope close. Reaping is now a pure function of the leased ports: a listener on a
      leased port or a `SWARM_PORT`/`SWARM_PORT_EXTRA`/`SWARM_DEV_URL` claim. Lane identity
      (`HERMES_SWARM_LANE_ID` / `SWARM_LANE_ID`) is deliberately *not* evidence on its own — every child
      carries it, so matching on it turned a retire sweep into "kill this lane's test runner" and made
      process attribution depend on whether a reap had run (the full-suite-only
      `test_v25_os_process_registry.py::test_two_concurrent_lanes_never_share_process_attribution`
      failure). Four cases, including
      `test_tool06_lane_identity_alone_is_never_evidence_for_a_kill`.
- [x] `OBS-09` — live write sites for `time_to_first_edit_ms` (once per step), `wasted_turn_ratio`
      (`(gate_blocks + submit_rejections) / max(1, turns)`), and `evidence_substituted_by_verdict` (a PASS
      bought with an independent verdict and no exit=0 evidence, idempotent per `(step, attempt)`). The
      last key was added to `_bus/scope_ops.SCOPE_METRIC_KEYS`, so the Board/HUD metric row carries it
      (`test_obs09_*`, 3 cases).
- [x] `HARN-01`/`HARN-02`/`CI-01`/`DOC-01` — `candidate_tree` never copies pytest's own temp roots, so a
      run without `--basetemp` cannot recurse into itself; no test reaches into the removed
      `threading.Timer._is_stopped`; `scripts/check_tool_namespaces.py` performs a real `9 + 7, 0
      collisions` check against a static bridge fixture and still fails on a collision;
      `scripts/verify_doc_truth.py` is true on this tree and is proven to fail on a stale
      `SCHEMA_VERSION` claim, a tag that exists claimed missing, a stale `§2` inventory and a stamp that
      is not a commit.
- [x] Full suite, no `--deselect`, no `--basetemp`:
      `python -m pytest packages/plugin/tests -q` → **`1713 passed, 17 skipped in 562.51s`**
      (Windows, Python 3.14.9, pytest 9.2.0).
- [x] Desktop contract: `node packages/desktop/build.mjs` → bundle byte-identical;
      `node packages/desktop/tests/surface.test.mjs` → `ALL CHECKS PASSED`.
- [x] CI truth gates in `.github/workflows/ci.yml` — `v28-*` branch trigger, Python `3.13`/`3.14` legs
      beside `3.11`, the namespace gate run with `--theirs` plus greps that fail on `SKIP` or a changed
      count, a `Doc truth` step running `scripts/verify_doc_truth.py`, and `fetch-depth: 0` on the two
      checkouts that run it (the stamp is an ancestor commit).
- [x] **CI caught one real gate defect on the first pushed run** (`49218382833`, six test jobs plus the
      docs job, all failing the same assertion): `docs/ARCHITECTURE.md: inventory is stamped 5e83f07,
      which is not a commit in this repository`. The stamp is the commit the inventory was measured at,
      so it is by definition the *parent* of the commit that carries it, and CI's default
      `fetch-depth: 1` cannot resolve an ancestor. The gate now reports that case as
      `outside this shallow checkout; cannot verify it here` and keeps failing a fabricated stamp in a
      complete repository (`test_doc_truth_cannot_call_a_shallow_ancestor_stamp_fabricated`, which
      builds a real `--depth 1 --no-local` clone), and both jobs that run the gate check out with full
      history.
- [x] **The new Python 3.14 CI leg found a timing assertion, not a code defect** (`49221541466`):
      `test_persistent_teammates_v71.py::test_scenario_a_persistent_lifecycle_find_or_spawn_and_concurrent_reserve`
      asserted `wake_count == 1` after a reuse-wake. A wake that loses the roster CAS is durably
      queued (`pending_wake = 1`, `wake_count` unchanged), so the old assertion measured which side of
      a race the machine landed on — it passed on 3.11 and 3.13 of the same commit and failed on 3.14.
      The case now asserts the contract ("claimed for exactly one wake": `wake_count + pending_wake ==
      1`), which still fails on a silent drop.
- [x] **The Windows leg then found a lying flag, not a timing flake** (`49224673537`):
      `test_cancel_stuck_thread_is_detached_and_releases_slot` failed on
      `record["roster_released"] is True` while every assertion about the roster row itself passed.
      `_release_abandoned_roster` returned True only when *its* `roster_park` call succeeded, so a
      transient `database is locked` (or a row the cancel path had already parked) reported "not
      released" for a row that was released. The flag is now the outcome — a row that is neither
      `active` nor `spawning` is released — and the case re-releases an already-parked row to pin it.
- [x] **The macOS leg exposed the other half of the same race** (`49227651015`): the same case then
      failed on `member.state != 'active'`, because abandonment is asynchronous (the record is
      published, then the row is parked on the detach path) and the test's connection could hold a WAL
      read snapshot from its earlier reads. The case now waits (5s) for both facts on a re-read
      snapshot, so a genuinely unreleased row still fails while the ordering of two writers does not.
- [x] CI run [`49234907483`](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/49234907483) at
      `63c94f7` — 8/8 jobs success: `ubuntu 3.11` `1701 passed, 29 skipped`, `ubuntu 3.13` `1701 passed,
      29 skipped`, `ubuntu 3.14` `1701 passed, 29 skipped`, `macos 3.11` `1702 passed, 28 skipped`,
      `windows 3.11` `1709 passed, 21 skipped`, plus `host doctor`, `desktop browser` and `docs
      consistency`. The three runs before it (`49218382833`, `49221541466`, `49227651037`) each found one
      real defect, listed above; no local-only `-n auto` or 3.11–3.13 run is claimed (this host has no
      `xdist` and no 3.11–3.13 environment with the plugin's dependencies installed).


### Wave 28.1 — the plugin SDK, one seam (28.1A) and the runner on public seams (28.1B)

Two halves, one landing commit on `v28-master`: `packages/plugin/tests/test_v28_01a_sdk_foundation.py`
(`SDK-01`…`SDK-09`, 28.1A) and `packages/plugin/tests/test_v28_01_sdk_foundation.py` (lane env, gateway
cwd, conversation rooms, 28.1B). The version stays `27.0.0`; no tag, Release or catalog entry is cut by
this wave.

- [x] `SDK-01` — **one seam, and no host internals.** `host_adapter().sdk` is `_host/sdk_compat.py` (one
      module instance whichever consumer asks first), and no runtime file reads
      `ctx._manager._cli_ref` any more: `_runner/hermes_bridge._ctx_agent` resolves the live parent agent
      and the parent toolsets through the context's own agent slot plus the `subagent_lifecycle`
      registry, and the parent agent a tool needs is filled in host-side by `ctx.dispatch_tool` (the
      host's own `PluginContext.dispatch_tool` sets `parent_agent` from `_cli_ref` when the interactive
      CLI has one and degrades when it does not). New cases:
      `test_runner_never_reads_the_private_cli_ref` tokenizes every runtime module, so a docstring may
      *name* the retired attribute while a real access fails the case, and
      `test_bridge_resolves_the_parent_without_a_manager` drives a context that raises on `_manager` and
      still expects both resolvers to answer.
- [x] `SDK-02` — `_hooks/config.py` reads YAML through the seam (`hermes_yaml`, with PyYAML as the
      documented fallback); zero raw `import yaml` in the files this wave migrated, and `config.yaml`
      overrides still parse.
- [x] `SDK-03`/`SDK-04`/`SDK-05` — `state.db` reads go through `sdk_compat.StateReader`:
      `open_persistence_reader` when the host ships it, a bounded read-only handle otherwise (including
      a store that is not a full Hermes store), no hand-built `mode=ro` URI and no `sqlite3.connect` of
      the host store in the migrated files, and the legacy read proven non-writing (no schema change, no
      new table, byte-identical file after a full read).
- [x] `SDK-06` — `plugin.yaml` is a doctor-shaped manifest v2: `manifest_version: 2`, `api_version: 1`,
      `license`/`homepage`/`kind`, three declarable `capabilities`, one dotted `config_keys` path, two
      advisory `requires_plugins` (ids only, no version ranges, so doctor cannot warn), `config_schema`
      types inside the host's known set, and tool/hook parity with the code.
- [x] `SDK-07` — `packages/plugin/pyproject.toml` declares `dependencies = []` and carries no
      `[build-system]` (a build backend would make tooling treat the plugin as a uv workspace member
      with a build step it does not have); the version stays in lockstep with `plugin.yaml`.
- [x] `SDK-08` — the model cache expires on `deadline_clock()` (suspend-aware), never on wall-clock time.
- [x] `SDK-09` — the room telemetry rollup answers from `state.db` through the seam; the caller carries
      no SQL.
- [x] 28.1B lane attribution — the process-wide `subprocess.Popen.__init__` patch is gone (Catalog Rule
      9): a lane's env is declared once with `ctx.register_session_env` (`lane_env_resolver`, `< 0.1 ms`)
      and read back out of the child environment by `adopt_lane_processes`/`sweep_lane_processes`. A
      spawn that was not handed the env is never attributed — attribution is evidence, not a guess about
      "the only lane running".
- [x] 28.1B gateway cwd — `_tools/common.resolve_agent_cwd()` (`agent.runtime_cwd.resolve_agent_cwd` →
      `ctx.session_cwd` → `SWARM_WORKSPACE_ROOT`/`HERMES_SESSION_CWD` → process cwd) replaces
      `os.getcwd()` in `_tools/confinement.py` and `_tools/scope.py`, so a slash command or tool running
      in the gateway daemon no longer resolves the daemon's own folder.
- [x] 28.1B conversation rooms — `_hooks/session_maps.py` keeps `session → lane` and
      `conversation → lane`, and `on_session_reset` / `on_session_delete` / `on_session_finalize` drop
      the bindings, so a compaction rotation keeps the room and a dead session leaves nothing behind.
      `conftest.py` restores the new module-level maps (`_LANE_ENV`, `_LANE_ENV_BY_CONVERSATION`,
      `_CONVERSATION_OF_SESSION`, the Windows selection caches) between tests.
- [x] Hook count reconciled to **20 declared / 20 registered**: `plugin.yaml` adds
      `on_session_delete` and `on_session_finalize`; `test_v25_arch_fixes.py` (registered count),
      `test_e2e_v7.py` (20 plus the three session-lifecycle names) and `test_v28_01a` (manifest equals
      `DECLARED_HOOKS`) all assert it, and the prose claims in `docs/ARCHITECTURE.md` and
      `docs/SUPPORT-MATRIX.md` now say 20.
- [x] `docs/ARCHITECTURE.md` §2 regenerated with `python scripts/verify_doc_truth.py --write`, and the
      generator now measures the new `_host/` package (`2` files / `985` L) instead of letting a new
      package fall out of the display rows (the *total* was already honest — it is measured from the
      tree, not summed from rows).
- [x] Full suite, no `--deselect`, no `--basetemp`, on Python `3.14.9` / pytest `9.2.0`:
      `python -m pytest packages/plugin/tests -q` → **`1707 passed, 18 skipped, 26 failed in 512.37s`**.
      Python `3.11.15` leg: `1705 passed, 18 skipped, 26 failed, 2 errors in 453.32s`; without the host's
      `ruamel.yaml` installed the same leg reports `28 failed, 2 errors`, the two extra being the
      `hermes_yaml` cases that fail with `ModuleNotFoundError: ruamel` (they pass once the dependency is
      installed — proved by installing it — and they are the only reason that leg looks worse).
- [x] Failure classification against a **HEAD-only worktree** (`963eac5`, same host, same interpreter):
      the 26 local failures are a strict subset of the 30 seen at HEAD, i.e. every one of them predates
      this wave. The single wave-caused failure was `test_doc_truth_gate_is_true_on_this_tree` (stale
      `§2` inventory plus two new test files) and it is fixed by the regeneration above. The four HEAD
      failures that no longer appear were repo-root litter (`tmp*` directories and `swarm-golden-repo-*`
      trees the suite itself leaves behind, which `candidate_tree` then cannot copy) and one UNC-path
      case; removing the litter clears them, which is what the classification run did.
- [x] The 26 are host-environment failures, not code: `hermes_cli` import needs `ruamel` (2 cases —
      `test_v10_bug2_*`, `test_v14_live_plugin_manager_*`), and the rest fail because a
      *python-spawned* `git`/`bash` cannot create files or MSYS shared objects on this box
      (`sh.exe: fatal error - NtCreateDirectoryObject(...): 0xC0000022`, `exit 3221225794`, and
      `git … Permission denied` on `.git/index.lock` in a scratch repository), which is why the
      `pipefail`, `hive_submit` evidence, `git04` worktree, shadow-repo and rollback cases cannot run
      here. CI's Windows leg at `63c94f7` ran the same cases green (`1709 passed, 21 skipped`).
- [x] Desktop contract unchanged: `node packages/desktop/build.mjs` → bundle byte-identical (no diff);
      `node packages/desktop/tests/surface.test.mjs` → `ALL CHECKS PASSED`.

**Residual deferrals (named, not silent).**

- `provides_locales` is deliberately **not** declared: 28.1 ships no `locales/` tree (v28.21 owns
  `en`/`ar` with `rtl: true`), and declaring the key without the files would make `hermes plugins doctor`
  look for a directory that is not there.
- `provides_commands` and `provides_skills` stay in the manifest even though the host's
  `_KNOWN_MANIFEST_FIELDS` (`hermes_cli/plugins_manifest.py`) does not list them, so a v2 load logs
  `unknown manifest field(s) ignored: provides_commands, provides_skills`. They are the installer's own
  contract (`scripts/install.py`, `test_v25_install_matrix.py`), a forward-compatible field never fails a
  load, and dropping them would break install verification — the warning is accepted, not papered over.
- The wave is `done` as landed capability, measured transitively by release CI run [50055656162](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/50055656162) at R1
  (`405e468`); it has no own pushed run at `ba49c35`. The log's own-SHA sequential rule was not met
  per wave.


### Wave 28.2 — lean companion ecosystem bridges: quota/budget reserve (28.2A) and delegation/`ctx.llm`/ACP (28.2B)

Two halves, one landing commit `9951340` on `v28-master`; this documentation commit follows it. The wave
lives in `packages/plugin/tests/test_v28_02a_quota_budget.py` (`9` cases) and
`packages/plugin/tests/test_v28_02b_delegation_acp.py` (`17` cases), plus one regression case added to
`test_v28_01_sdk_foundation.py`. The version stays `27.0.0`; no tag, Release or catalog entry is cut.

- [x] 28.2A quota headroom — `_host/quota_bridge.py` reads `$HERMES_HOME/quota_cache.json` (freshness
      TTL, rolling windows, reset timestamps, special-reset windows) and otherwise calls the host's
      read-only `agent.account_usage.fetch_account_usage(..., read_only=True)`; `read_provider_headroom`
      does zero network I/O and never rotates credentials. At `>=90%` used it selects a healthier
      `advanced-delegation` route (`fast`/`deep`/`local`) and rotates credentials on `429` via the host's
      retry-after parser before parking.
- [x] 28.2A paused timer — when every eligible route is exhausted the scope parks in
      `paused_quota_timer` with a persisted watchdog alarm; `_watchdog/sweep.py` fires the wake at
      `reset_at + 60s`, independent of the 1 s idle loop. `hermes_bridge` / pre-LLM hooks consult the
      bridge on high-fanout spawns and API errors.
- [x] 28.2A budget reserve — `_hooks/telemetry_budget.py` prices usage through the host's
      `agent.usage_pricing.CostResult` (with the local fallback), honors `0 = unlimited` for both
      `max_cost_usd` and `max_tokens`, locks `15%` for `@verifier`/judges and `@synthesizer`, downshifts
      helpers at `75%`, and records the wrap-up directive at `85%` so verified work still lands at cap.
- [x] 28.2B delegation reuse — `_host/delegation_compat.py` reads `delegation.backends.model_map`
      (`fast`/`deep`/`local`), `profile_routes.profiles`, and
      `$HERMES_HOME/plugin-data/advanced-delegation/routing-ledger.jsonl` read-only, redacting every
      secret key; role profiles, `.swarm/project.yaml` and `hive_spawn` can bind a seat to `route:` or
      `profile_route:`, and `/swarm routes` plus the read-only `plugin.hermes-swarm.delegation_routes`
      RPC expose the table with a pointer to `hermes delegation config`.
- [x] 28.2B zero `DelegationProvider` collision — `plugin.yaml` adds `delegation_provider_opt_in`
      (default `false`); `register()` only calls the legacy `_register_delegation_provider` when that
      key is explicitly enabled, with `_RUNTIME_CONFIG_DEFAULTS` / `policies.CONFIG_DEFAULTS` parity.
      `test_register_never_adds_competing_delegation_provider_by_default` proves an importable
      `agent.delegation_provider` still receives no registration by default and exactly one when opted in.
- [x] 28.2B `ctx.llm` micro-calls and optional ACP — `_host/acp_worker.py` registers the three plugin
      auxiliary tasks (`hermes_swarm_steward`, `hermes_swarm_canonicalizer`,
      `hermes_swarm_utterance_classifier`) and routes one-shot micro-calls through
      `ctx.llm.complete(..., task=...)`, returning `{ok: false}` when the host has no `ctx.llm`. It wraps
      `agent.acp_client` as `driver='acp'`, confined to the lane worktree, clamped to `depth=1`, and
      checked post-turn by the verifier; `host_adapter` exposes the optional `delegation` / `acp_client` /
      `plugin_llm` seams.
- [x] 28.2B Cockpit — `packages/desktop/src/13b-settings.js` adds the read-only "Advanced Delegation
      Routes" view (no secret values, `hasKey` boolean only) and `packages/desktop/plugin.js` is rebuilt;
      `node packages/desktop/build.mjs` is byte-stable.
- [x] Reported issues classified: the `test_v28_01` session-folder failure reproduces when the host's
      `agent.runtime_cwd.resolve_agent_cwd` is importable and returns the daemon launch dir (it
      pre-dates 28.2, same behaviour at HEAD in that environment); `_tools/common.resolve_agent_cwd`
      now consults `ctx.session_cwd` first and the regression case covers both paths. The visual-oracle
      browser console error did not reproduce: `browser_verify.mjs` ends
      `ALL BROWSER VERIFICATION CHECKS PASSED` with `Zero console errors` and `Zero uncaught page
      errors`. The stale `docs/ARCHITECTURE.md` §2 inventory was wave-caused and is regenerated last
      with `scripts/verify_doc_truth.py --write` (`doc truth: OK`).
- [x] Wave-caused test failure fixed: adding the new config key tripped
      `test_v23_needs_you_sse_config_parity_and_install_uninstall` on the missing runtime/policy
      defaults; both default tables were updated and the case passes.
- [x] Full suite, no `--deselect`, no `--basetemp`, Python `3.11.15`: `python -m pytest
      packages/plugin/tests -q` → **`27 failed, 1731 passed, 18 skipped, 2 errors in 420.29s`**.
      Against the HEAD-only worktree run on this host (`28 failed, 1683 passed, 17 skipped, 2 errors`),
      the failure set is a strict subset (29 entries vs 30; zero new failures). The failures are
      host-environment only: 2 `hermes_yaml` cases fail with `ModuleNotFoundError: ruamel`, and the rest
      fail because a python-spawned `git`/`bash` cannot create MSYS shared objects on this box
      (`NtCreateDirectoryObject(...): 0xC0000022`, `exit 3221225794`) or because repo-root `tmp*`
      test litter is not removable/copyable (`Errno 13 Permission denied`) — the same proof recorded
      for Wave 28.1, with the Windows CI leg at `63c94f7` running the same cases green.
- [x] Python `3.14.9` targeted wave run: `test_v28_01_sdk_foundation.py` + both 28.2 test files →
      `35 passed`; desktop `surface.test.mjs` → `ALL CHECKS PASSED`; `browser_verify.mjs` →
      `ALL BROWSER VERIFICATION CHECKS PASSED`.

**Residual deferrals (named, not silent).**

- The wave is `done` as landed capability, measured transitively by release CI run [50055656162](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/50055656162) at R1
  (`405e468`); neither `9951340` nor this documentation commit has an own pushed run.
- The legacy `DelegationProvider` is intentionally **not** registered by default; an operator who
  still wants `swarm_model_tiers` role routing through `/delegation` must set
  `delegation_provider_opt_in: true`. `advanced-delegation` remains the sole default owner of
  delegation routing, keeping `/delegation` and `delegate_task` prompt caching undisturbed.
- ACP execution is optional per seat and requires the host's `agent.acp_client`; without it the seat
  reports a typed unavailable error instead of falling back silently. `ctx.llm` micro-calls degrade to
  `{ok: false}` on hosts without the auxiliary-task API.
- The quota bridge depends on the companion `rarf/hermes-quota-plugin` cache or the host's read-only
  `account_usage` snapshot; it does not implement a billing engine or network quota polling.

### Wave 28.3 — `.swarm/` project architecture, 3-layer config cascade and folderless Topic Spaces

One landing commit `794c6cd` on `v28-master`; this documentation commit follows it. New code lives in
`packages/plugin/_spaces/{__init__,_common,watcher,cascade,resolver,packs}.py` (`6` modules) with
`packages/plugin/tests/test_v28_03_spaces_and_cascade.py` (`9` cases), plus edits to
`_bus/lineage.py` (`space_bindings`), `_hooks/lifecycle.py` (session-delete purge wrapper),
`_tools/scope.py` (folderless scope-open binding + shadow repo), `commands.py`
(`/swarm space|init|pack`) and `store_schema.py` (`LINEAGE_TABLES` metadata). The version stays
`27.0.0`; no tag, Release or catalog entry is cut.

- [x] Homeless/default-directory isolation — `_spaces/resolver.py` classifies unset/`$HERMES_HOME`/
      `$HERMES_HOME/workspace`/`$HOME`/OS temp roots/`/` as `homeless_default`; every conversation is
      bound to its own Topic Space under `plugin_data_dir("hermes-swarm")/spaces/<YYYYMMDD>-<slug>-<id6>/`
      with `deliverables/`, `sources/` and the standard `.swarm/` tree. Two concurrent folderless chats
      get distinct Topic Spaces and persisted bindings
      (`test_two_concurrent_folderless_chats_get_isolated_topic_spaces`), and a repeat resolve reuses the
      same space (`created: false`).
- [x] Named Spaces — `/swarm space list|save <name>|attach <name>|detach` promotes the current Topic
      Space in place to permanent `spaces/<name>/`, attaches a chat to an existing Named Space, and
      detaches; `save_space`/`attach_space`/`detach_space` keep `(conversation_id -> space_path)` rows in
      `session_lineage.db` (`space_bindings`, additive schema).
- [x] 3-layer cascade with live hot-reload — `_spaces/cascade.py` resolves
      `Global ($HERMES_HOME/swarm/config.yaml, taste.md, roles/workflows/rubrics/templates)` ->
      `Project/Attached Space (project.yaml, local.yaml, PINNED.md, roles/workflows/rubrics/templates)` ->
      per-run override via recursive `deep_merge`. Every YAML/Markdown read is keyed on
      `(mtime_ns, size)` through `_spaces/watcher.py`, so on-disk edits are visible on the next resolve
      without restart (`test_cascade_hot_reloads_yaml_and_markdown_without_restart`).
- [x] Ghost Mode (`hidden_in_bus`) — the same `.swarm` tree is stored under
      `plugin-data/hermes-swarm/project-dna/<realpath_sha12>` and writes zero files into `project_root`
      (`test_hidden_in_bus_leaves_zero_files_in_project_root`), including the `/swarm init` command path.
- [x] Portable `.swarmpack` bundles — `/swarm pack export|import <file.swarm.yaml>` exports only
      `project.yaml`, `PINNED.md` and `roles/workflows/rubrics/templates/wiki`; `local.yaml`, `outbox/`,
      `tools/`, secret-named files are excluded, home-directory prefixes are redacted, and traversal
      entries are refused on import (`test_pack_round_trip_and_excludes_personal_data`).
- [x] `/swarm init [--link]` — creates the standard tree and global library, detects existing
      `AGENTS.md`/`CLAUDE.md`/`.claude`/`.cursorrules`, and optionally links them into
      `.swarm/wiki/INSTRUCTIONS.md` (`test_init_detects_instruction_files_and_writes_standard_tree`).
- [x] Scope integration and deletion purge — `_tools/scope.py` resolves a folderless root scope's open
      into its bound Topic/Named Space, records `space_kind`/`space_name`/`space_path` in the loop spec
      and eagerly materializes the space shadow repo
      (`test_hive_scope_open_in_default_dir_uses_topic_space`). `_hooks/lifecycle.py` wraps
      `_hooks.session_maps._on_session_delete` so deleting a chat immediately purges its unpinned
      ephemeral Topic Space while pinned Named Spaces survive
      (`test_on_session_delete_purges_unpinned_topic_spaces`).
- [x] Schema migration review — `space_bindings` and `idx_space_bindings_path` are appended to
      `_LINEAGE_V2_STATEMENTS` as `CREATE TABLE IF NOT EXISTS` / `CREATE INDEX IF NOT EXISTS`;
      `LINEAGE_SCHEMA_VERSION` stays `2`. Read helpers (`space_binding_get`, `space_binding_list`) open
      the DB read-only, return empty on a table-less pre-28.3 DB and never create or mutate it; the first
      write (`space_binding_set`) migrates lazily inside the existing write transaction and preserves
      existing `swarm_catalog` rows (verified by an isolated probe against a hand-built v2 DB without the
      table: reads returned `None`/`[]` with `user_version = 2` and no new table, then the write created
      the table + index and kept the pre-existing catalog row).
- [x] Cascade review — the combined diff contains no second config-cascade resolver: `_spaces/cascade.py`
      is the single 3-layer merge owner and `_spaces/watcher.py` the single signature cache. The
      per-layer lazy loader shims in `_tools/scope.py`, `_hooks/lifecycle.py` and `commands.py` are
      bootstrap helpers, and `commands._command_conversation_key` mirrors `resolver.conversation_key`
      (noted as a cleanup deferral below).
- [x] New wave tests: `.venv311` Python `3.11.15`:
      `python -m pytest packages/plugin/tests/test_v28_03_spaces_and_cascade.py -q` -> `9 passed`.
- [x] Full suite, no `--deselect`, no `--basetemp`, Python `3.11.15`: `python -m pytest
      packages/plugin/tests -q` -> **`27 failed, 1740 passed, 18 skipped, 1 warning, 2 errors in
      439.14s`**. Failure classification against `86df2f0`: a clean `86df2f0` worktree run of the same
      `29` node ids in the same `.venv311` returns `26 failed, 1 passed, 2 errors`; the 27th failure
      (`test_v14_vision_primary.py::test_v14_wave4b_red_team_qa_tree_ast_shell_and_shadow_regressions`)
      is checkout-path dependent — it passes when the worktree path lacks the literal `hermes-swarm` and
      fails at both `86df2f0` and HEAD when the path contains `hermes-swarm` (reproduced in a
      `hermes-swarm-baseline` worktree), because the temp path string matches the memory-pollution guard
      regex. The remaining failures are host-environment only: 2 `ModuleNotFoundError: ruamel` imports
      from the host's `hermes-agent`, MSYS `NtCreateDirectoryObject(...): 0xC0000022` failures for
      python-spawned `git`/`bash`, and repo-root temp-dir permission errors (`Errno 13`). Zero
      wave-caused failures.
- [x] Doc truth — `scripts/verify_doc_truth.py` failed only on the stale `§2` inventory before
      regeneration; regenerated last with `scripts/verify_doc_truth.py --write` -> `doc truth: OK`, and
      `test_v28_00_v27_residuals.py::test_doc_truth_gate_is_true_on_this_tree` passes.

**Residual deferrals (named, not silent).**

- The wave is `done` as landed capability, measured transitively by release CI run [50055656162](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/50055656162) at R1
  (`405e468`); neither `794c6cd` nor this documentation commit has an own pushed run.
- Wave 28.4 owns the 3-tier file-backed brain and lease fold-up; this wave creates `.swarm/brain/` only
  as the standard scaffold directory, with no brain files or fold-up lifecycle.
- The 3-layer cascade is available through `_spaces.resolve_cascade` and the `/swarm`, `hive_scope`
  paths added here; pre-existing delegation/route readers still read `.swarm/project.yaml` directly and
  are not migrated to the cascade in this wave.
- `commands._command_conversation_key` duplicates the env/room lookup in `resolver.conversation_key`;
  a follow-up can delegate to the resolver helper so the two cannot drift.
- `/swarm init --link` only writes `.swarm/wiki/INSTRUCTIONS.md`; it never edits existing
  `AGENTS.md`/`CLAUDE.md`/`.cursorrules` files.
- `_LINEAGE_V2_STATEMENTS` grows a third table while `LINEAGE_SCHEMA_VERSION` remains `2`; an older
  plugin build reading a migrated DB ignores `space_bindings` (no existing statements were altered).

### Wave 28.4 — the 3-tier file-backed cognitive brain and lease fold-up

One landing commit `3c75d89` on `v28-master`; this documentation commit follows it. New code lives in
`packages/plugin/_brain/{__init__,layout,ledger,lease_desk,fold_up}.py` (`5` modules, `3,023` lines) with
`packages/plugin/tests/test_v28_04_three_tier_file_brain.py` (`9` cases, `644` lines) and
`packages/plugin/tests/test_v28_04_brain_wiring.py` (`9` cases, `557` lines), plus edits to
`_hooks/lifecycle.py`, `_runner/{spawn,child_turn,wake_steer}.py`, `_tools/submit.py`,
`_board/projection.py`, `packages/desktop/src/11-panel.js` and the rebuilt
`packages/desktop/plugin.js`. The version stays `27.0.0`; the schema stayed at v9 and
`LINEAGE_SCHEMA_VERSION = 2` is untouched (the schema later moved to v10 in Wave 28.7 and v11 in Wave 28.8), and no tag, Release or catalog entry is cut.

- [x] Tier 1 durable project brain — `_brain/layout.py` resolves `<project_or_space>/.swarm/brain/` with
      `NORTH_STAR.md` (single writer: Primary), `ledger.json` (single transactional writer:
      `_brain/ledger.py`), `HANDOVER.md` (rolling window, default `10`, `0 = unlimited`) and
      `domains/<slug>/BRIEF.md`. `ensure_project_brain` is idempotent and never clobbers an existing
      Primary edit; a missing/non-directory root is a hard no-op that never creates the workspace
      (`test_tier_layout_ensure_brain_and_ownership_keys`,
      `test_ensure_project_brain_is_noop_for_missing_or_non_directory_root`).
- [x] Single-writer ownership and atomic IO — every file has exactly one owner key
      (`primary`, `coordinator`, `lead:<ws>`, `worker:<lease>`), cross-owner writes raise
      `PermissionError`, and `primary`/`@coordinator`/3 `@lead`s/12 `@worker`s run 17 concurrent
      writers with zero lost writes or content leaks
      (`test_zero_file_write_collisions_across_primary_coordinator_leads_and_workers`); atomic file
      locks live outside the user's git tree and `_brain_add_git_exclude` keeps `.swarm/brain/` out
      of a git project's diff.
- [x] Anti-amnesia ledger — structured JSON requirement rows with atomic concurrent flips from 8
      threads, verified-only `passes: false -> true`, refusal to delete or rewrite `requirement`
      text, and typed `LedgerError`/`LedgerIntegrityError` failures
      (`test_ledger_is_atomic_and_blocks_deletion_and_rewrite`).
- [x] Helpers are stateless; Workers and Judges get Tier-3 flight-recorder leases — `@briefer`,
      `@chore`, `@toolsmith`, `@secretary`, `@refinery`, `@stewards` create zero lease directories;
      Workers/Judges get `missions/<scope_id>/leases/<step>_<role>_<hash4>/` with `COMPASS.md`,
      `CHECKLIST.json`, `NOTES.md`, `raw_logs/` and `SWARM_LEASE_DIR`
      (`test_helpers_are_stateless_and_create_zero_lease_dirs`,
      `test_worker_and_judge_get_lease_helpers_stay_stateless`,
      `test_wake_binds_lease_dir_through_register_session_env`).
- [x] Fold-up and GC — terminal submit/retire folds a lease into workstream `RESEARCH.md`/`EVIDENCE.md`,
      deletes the disposable lease directory immediately, carries Ruled-Out Dead Ends into Attempt 2
      (`COMPASS.md` plus the step packet), and `scope_close` folds verified workstreams into
      `HANDOVER.md`, flips verified ledger items, calls an optional cartographer hook and removes the
      mission tree (`test_attempt_two_receives_attempt_one_ruled_out_dead_ends`,
      `test_scope_close_leaves_zero_lease_folders_and_domain_knowledge`,
      `test_hive_submit_done_folds_lease_and_persists_dead_ends`,
      `test_scope_close_folds_flips_invokes_cartographer_and_removes_mission`). Fold-up fails safe for
      missing leases, helper seats and an unavailable `_brain` package
      (`test_fold_up_is_failsafe_for_missing_and_helper_leases`,
      `test_fail_safe_when_brain_is_unavailable`).
- [x] Lifecycle/surface wiring — `bus.scope_open`/`scope_close`/`scope_cancel` wrappers drive brain
      open/close folds; `subagent_start/stop` ensure seats and fold departing leases;
      `spawn`/`child_turn`/`wake_steer` bind `SWARM_LEASE_DIR` through `ctx.register_session_env` and
      `proc_tree`; `hive_submit` folds on terminal verdict/status; board projection exposes
      `brain`/leases/ledger; the Cockpit renders the compact `BrainLeaseRow`
      (`test_scope_open_creates_project_brain`, `test_bus_scope_close_wrapper_runs_close_fold`,
      `test_board_projection_exposes_brain_and_lease_paths`; Desktop `surface.test.mjs` and
      `browser_verify.mjs` pass with zero console/page errors).
- [x] Combined-diff review and integration fixes — the three lazy `_brain` adapters now keep the owning
      package root first so a `plugin._brain` loaded by another harness cannot shadow the sibling
      package (fixing the full-suite-only wiring failures); `ensure_project_brain` and
      `_brain_ensure_project` reject missing/unwritable roots without creating `.swarm`; the
      durable `.swarm/brain` metadata is accounted for in legacy assertions — the missing-workspace
      pause contract removes the whole tree before probing (assertions unchanged), the non-git undo
      test snapshots after scope setup, and SwarmBench scenario 08 ignores `.swarm/` in its
      fingerprint exactly as shadow git excludes it. No duplicate cascade resolver or second ledger
      writer was introduced.
- [x] New wave tests: `.venv311` Python `3.11.15`:
      `python -m pytest packages/plugin/tests/test_v28_04_brain_wiring.py
      packages/plugin/tests/test_v28_04_three_tier_file_brain.py -q` -> `18 passed`.
- [x] Full suite, no `--deselect`, no `--basetemp`, Python `3.11.15`: `python -m pytest
      packages/plugin/tests -q` -> **`27 failed, 1758 passed, 18 skipped, 1 warning, 2 errors in
      451.44s`** (after the §2 inventory regeneration; `test_doc_truth_gate_is_true_on_this_tree`
      passes). Failure classification against `062abc9` and the prior `python 3.11` baseline log:
      every remaining failure is host-environment only — 2 `ModuleNotFoundError: ruamel` imports
      from the host's `hermes-agent`, MSYS `NtCreateDirectoryObject(...): 0xC0000022` failures for
      python-spawned `git`/`bash`, repo-root temp-dir ACL errors (`Errno 13`), and the
      checkout-path-dependent `test_v14_wave4b_red_team_qa_tree_ast_shell_and_shadow_regressions`;
      zero wave-caused failures. Before the integration fixes the same run had 38 failed including
      the six full-suite wiring shadowing cases, the missing-workspace/undo `.swarm` cases and
      scenario 08 — all fixed and re-verified.
- [x] Desktop bundle and checks: `node packages/desktop/build.mjs` -> `plugin.js` v27.0.0 (29 modules,
      `node --check OK`); `node packages/desktop/tests/surface.test.mjs` -> `ALL CHECKS PASSED`;
      `node packages/desktop/tests/browser_verify.mjs` -> `ALL BROWSER VERIFICATION CHECKS PASSED`
      (zero console/page errors).
- [x] Doc truth — `scripts/verify_doc_truth.py` failed only on the stale `§2` inventory before
      regeneration; regenerated last with `scripts/verify_doc_truth.py --write` -> `doc truth: OK`,
      and `test_v28_00_v27_residuals.py::test_doc_truth_gate_is_true_on_this_tree` passes.

**Residual deferrals (named, not silent).**

- The wave is `done`: CI run [`49422655154`](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/49422655154)
  measured `4c5e4ff` (landing `3c75d89` plus the documentation commits `7eaad89`, `4c5e4ff`) with all 8
  jobs green; the next wave, `28.5`, owns the remaining long-horizon work.
- The lazy `_brain` adapters (`_brain_pkg_roots`/`_brain_modules`/`_brain_fn`/`_brain_invoke`) are
  repeated in `_hooks/lifecycle.py`, `_runner/spawn.py`, `_board/projection.py` and `_tools/submit.py`
  instead of living in one shared helper; they stay fail-safe and lazy, but a follow-up can consolidate
  them behind one accessor.
- Attempt-2 dead-end persistence rides on the step packet (`brain_ruled_out_dead_ends`); the `ledger`
  and `HANDOVER` readers are in place, but Wave 28.5 owns recency-window recitation, shift handovers and
  spin detection (`_brain/recitation.py`, `shift_ritual.py`, `spin_detector.py` are not added here).
- `_brain_cartographer_hook` invokes `@cartographer` only when that optional hook exists; the Steward
  Guild that owns a real `_stewards.cartographer` lands in Wave 28.16.
- Brain writes are fail-safe no-ops when the `_brain` package is unavailable; the board slice then
  reports `available: false` and zero leases rather than degrading submit/close behavior.

### Wave 28.5 — Long-Horizon Focus & Anti-Drift Engine: recency-window recitation, shift handovers and zero-progress spin detection

One landing commit `c4e0832` on `v28-master`; this documentation commit follows it. New code lives in
`packages/plugin/_brain/{recitation,spin_detector,shift_ritual}.py` (`3` modules, `1,798` lines) with
`packages/plugin/tests/test_v28_05_recitation_and_handover.py` (`9` cases, `588` lines), plus edits to
`_hooks/{pre_llm,post_tool,pre_tool}.py` and `_tools/submit.py`. The version stays `27.0.0`;
the schema stayed at v9 and `LINEAGE_SCHEMA_VERSION = 2` is untouched (Wave 28.7 later moved
the schema to v10 in Wave 28.7 and v11 in Wave 28.8), and no tag, Release or catalog entry is cut.

- [x] Manus-style recency-window goal recitation — `_brain/recitation.py` counts tool calls per session
      (deduped by `tool_call_id`, scope-bound so a scope switch resets the window), fires a compact
      `<= 160`-token `[COMPASS & FOCUS PULSE]` every `recitation_interval_calls` (default `5`,
      **`0 = off`**) or immediately after a compaction (`note_compaction`) or a `> 12 KB` spilled
      terminal output (`note_spill` / spill markers, threshold `log_spill_threshold_chars`). Pulses are
      seat-specific (Primary `NORTH_STAR.md` + ledger counts, `@coordinator` `FOCUS.md`/plan,
      `@lead` `WS_PLAN.md` + lane statuses, Worker `COMPASS.md` + `CHECKLIST.json` + ruled-out dead
      ends). `_hooks/pre_llm.py` injects them only through the ephemeral `{"context": ...}` return, so
      the system prompt and persisted history stay byte-stable
      (`test_sixty_distinct_ssh_commands_zero_blocks_with_focus_pulses`,
      `test_spill_over_12kb_forces_immediate_pulse`, `test_post_compaction_handover_and_immediate_pulse`).
- [x] Pure zero-progress spin detection — `_brain/spin_detector.py` intervenes only when the **identical**
      `(normalized tool, normalized args/cmd, normalized failure signature)` repeats
      `repeat_error_threshold` consecutive times (default `4`, **`0 = unlimited/off`**) with no
      intervening progress; distinct `ssh`/`scp`/`docker`/compiler/benchmark commands are exempt
      (`is_freedom_command`), so 60 distinct SSH commands produce zero blocks and zero rabbit-hole
      warnings. The pivot prompt names `NOTES.md` / `Ruled-Out Dead Ends` and
      `hive_post(kind='blocker')`, and editing `NOTES.md`/`CHECKLIST.json` clears it
      (`test_four_identical_failing_commands_trigger_spin_pivot`,
      `test_repeat_error_threshold_zero_disables_spin_intervention`,
      `test_same_command_with_different_failure_signatures_does_not_spin`). `@coordinator` gets only
      the advisory `[ORCHESTRATOR FOCUS REMINDER]` after 5 solo shell commands, never a block
      (`test_orchestrator_anti_hero_nudge_is_advisory`).
- [x] Shift-handover ritual and deterministic shift-start packet — `_brain/shift_ritual.py` writes
      `HANDOVER.md` entries (rolling window `handover_max_entries`, default `10`) on scope
      close/suspend/pause/wrap from `post_tool_call`, on `/swarm pause` / `/swarm wrap` turns, and on
      `post_compaction`; dead ends accumulate across entries, and a new non-subagent session in the
      same project gets the `[SHIFT-START ORIENTATION]` packet exactly once per `(session, brain)`
      (`test_multi_session_handover_preserves_dead_ends_and_shift_start`). `/swarm ...` command turns
      deliberately receive no packet, preserving the v13 command-layer semantics.
- [x] Early-victory checklist gate — Worker `hive_submit(done)` is refused with a typed
      `checklist_incomplete` error and fix example while `CHECKLIST.json` has unfinished items, unless
      the submit carries an explicit `partial`/`blocker` explanation; the auto-seeded objective
      placeholder (`create_lease(checklist=None)`, matched by step name/lane key/work-packet
      objective) never blocks a legacy lane
      (`test_checklist_gate_blocks_premature_done_and_names_item`).
- [x] Wiring and fail-safe review — `pre_tool.py` keeps the breaker identical-tuple-only and adds the
      `pre_tool_block` pending intervention; `post_tool.py` records calls (deduped against the
      pre-tool attempt counter), observes spills/spin/anti-hero and writes scope-end handovers;
      `pre_llm.py` emits pulses and shift packets; `submit.py` runs the checklist gate. Every adapter
      is lazy and `fail-safe` (missing `_brain` or exceptions are no-ops) and no handler raises.
- [x] New wave tests: `.venv311` Python `3.11.15`:
      `python -m pytest packages/plugin/tests/test_v28_05_recitation_and_handover.py -q` -> `9 passed`.
- [x] Full suite, no `--deselect`, no `--basetemp`, Python `3.11.15`: `python -m pytest
      packages/plugin/tests -q` -> **`27 failed, 1767 passed, 18 skipped, 1 warning, 2 errors in
      477.24s`** (after the `§2` inventory regeneration; `test_doc_truth_gate_is_true_on_this_tree`
      passes). Failure classification against `4ff0cb9`: a clean worktree at `4ff0cb9` in the same
      `.venv311` ran the same 30 failure/error node ids and returned `27 failed, 2 errors, 1 passed`
      (`test_doc_truth_cannot_call_a_shallow_ancestor_stamp_fabricated` included); every remaining
      failure is host-environment only (2 `ModuleNotFoundError: ruamel` imports from the host's
      `hermes-agent`, MSYS `NtCreateDirectoryObject(...): 0xC0000022` failures for python-spawned
      `git`/`bash`, repo-root temp-dir ACL errors, and the checkout-path-dependent
      `test_v14_wave4b_red_team_qa_tree_ast_shell_and_shadow_regressions`). Zero wave-caused failures.
- [x] Integration fixes after the first full run (`43 failed`): (1) the checklist gate's auto-seed
      exemption compared only step name/lane key, so 15 existing tests that submit with a fresh
      objective-seeded lease failed (`swarmbench` scenarios/receipts, `v13`, `v14`, `v25_profile_e2e`
      `P5`/`P7`, `v90`, `e2e_v7`); it now also matches the work-packet `objective`/`brief`; (2) the
      shift-start packet leaked into `/swarm ...` Turn-1 slash turns and duplicated the command
      layer (`v13` KV-cache sticky test); it is now skipped for slash-swarm messages. The only other
      wave-caused failure was the stale `§2` inventory, fixed by regeneration.
- [x] Doc truth — regenerated `docs/ARCHITECTURE.md` §2 last with
      `python scripts/verify_doc_truth.py --write` -> `doc truth: OK`, and
      `test_v28_00_v27_residuals.py::test_doc_truth_gate_is_true_on_this_tree` passes.

**Residual deferrals (named, not silent).**

- The wave is `done` as landed capability, measured transitively by release CI run [50055656162](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/50055656162) at R1
  (`405e468`); landing commit `c4e0832` and this documentation commit have no own pushed run.
- The lazy loaders `_brain_focus_module` (repeated in `_hooks/{pre_llm,post_tool,pre_tool}.py`) and
  `_brain_shift_module` (`_tools/submit.py`) duplicate the fail-safe adapter pattern already deferred
  by Wave 28.4; a follow-up can consolidate them behind one accessor (the mode adapters remain
  deliberately independent so a missing `_brain` never breaks a hook).
- Recitation pulses are in-process RAM only; they do not persist across a process restart, and
  `repeat_error_threshold` / `recitation_interval_calls` / spill-threshold overrides are read from
  env/ctx/config at call time.
- The `§2` inventory areas in `scripts/verify_doc_truth.py` still enumerate the pre-28.3 functional
  directories and do not include `_brain/` or `_spaces/`; measuring them is a script follow-up, not a
  Wave 28.5 code change.

### Wave 28.6 — Dual Human Interaction Modes (`Pyramid` default vs. `Room` opt-in), Primary Concierge & `/swarm help` QoL

One landing commit `f892e7d` on `v28-master`; this documentation commit follows it. New code:
`packages/plugin/_policies/feature_catalog.py` (`753` lines), plus interaction/concierge policy in
`packages/plugin/_policies/config.py`, directives in `_hooks/pre_llm.py`, `hive_scope(action='capabilities')`
in `_tools/scope.py`, the Master Table/QoL command suite in `commands.py`, room settings in
`dashboard/routes_write.py`, and the cockpit composer/explorer in `packages/desktop/src/{08-board.js,11-panel.js}`
(rebuilt `plugin.js`, `29` modules, `v27.0.0`). Tests: `test_v28_06a_interaction_modes.py` (`8` cases,
`457` lines) and `test_v28_06b_help_qol.py` (`15` cases, `525` lines). The version stays `27.0.0`;
`SCHEMA_VERSION` and `LINEAGE_SCHEMA_VERSION` are untouched and no tag/Release/catalog entry is cut.

- [x] `interaction_mode: pyramid` (default) vs `room` (opt-in) declared in `plugin.yaml`,
      `_policies/config.CONFIG_CHOICES`/`CONFIG_DEFAULTS`, `.swarm` cascade defaults and per-run
      `--room`/`--pyramid` flags; `proactive_suggestions: smart|frequent|off`. Pyramid keeps human
      contact strictly `User <-> Primary <-> @coordinator`; room unlocks direct human/group interaction
      (`/swarm say @agent|all`). Precedence: per-run > local > project > global > plugin config > default.
- [x] Primary concierge pitch (`feature_catalog.primary_pitch`) emits 2–3 concrete options for
      open-ended requests under `smart`/`frequent`, never under `off`; pre-LLM directives are plain
      ephemeral `{"context": ...}` returns and never mutate persisted history.
- [x] `hive_scope(action='capabilities', intent=..., query=...)` sub-5 ms DB-free catalog lookup over
      six user intents, and a completeness test tying manifest commands/tools, workflows, domain packs,
      `.swarm/` dirs, config choices and directive families to the catalog.
- [x] `/swarm help` Master Table (6 intent rows, <=14 lines), `/swarm help <topic>` typo repair,
      `/swarm suggest` (five tailored commands), `/swarm dry-run <goal>` zero-token preview,
      `/swarm why`, interactive `/swarm init` via `ctx.ask_choice` persisting `interaction_mode: room`,
      and `/swarm say` with pyramid refusal / room delivery; desktop Capability & Recipe Explorer mirrors
      the same six intents and Room composer gating.
- [x] Config parity and schema gaps closed: `interaction_mode`/`proactive_suggestions` added to
      `_hooks/state.py::_RUNTIME_CONFIG_DEFAULTS` and `_hooks/config.py` live refresh (with invalid values
      falling back), `policies._plugin_config_section` no longer lets a default runtime value shadow an
      explicit `config.yaml` setting; `schemas.HIVE_SCOPE` declares the `capabilities` action and `intent`
      property; `busy_policy="dispatch"` is now wired through `__init__.py`'s
      `register_command(..., **supported_kwargs)` for all six swarm commands (no host without the kwarg
      is broken).
- [x] Pre-LLM interaction/concierge injection is scoped to actually armed sessions or teammates: it is
      skipped for `/swarm ...` slash turns, `steer` delivery envelopes (keeps SEC-03's single data-only
      prompt-injection envelope), and swarm/sender notice frames; an armed-state snapshot is taken before
      the hook auto-arms a bare open scope so cold/baseline scope rows keep returning `None`
      (`v82` stale-notice/lifecycle and `v722` scoped-bseq tests stay green).
- [x] New wave tests: `.venv311` Python `3.11.15`: `python -m pytest
      packages/plugin/tests/test_v28_06a_interaction_modes.py packages/plugin/tests/test_v28_06b_help_qol.py
      -q` -> `23 passed`.
- [x] Desktop rebuilt (`node packages/desktop/build.mjs`, `29` modules, `node --check OK`) and
      `node packages/desktop/tests/surface.test.mjs` -> `ALL CHECKS PASSED`,
      `node packages/desktop/tests/wave4c.test.mjs` -> `ALL WAVE 4C CHECKS PASSED`,
      `node packages/desktop/tests/browser_verify.mjs` -> `ALL BROWSER VERIFICATION CHECKS PASSED`.
- [x] Full suite, no `--deselect`, no `--basetemp`, Python `3.11.15`: `python -m pytest
      packages/plugin/tests -q` -> **`28 failed, 1789 passed, 18 skipped, 1 warning, 2 errors in
      490.26s`** before the `§2` regeneration; the only wave-caused failure was the stale `§2`
      inventory gate (now passing after regeneration), and the remaining `27 failed` / `2 errors`
      node IDs are identical to the `08475d0` baseline run (host-environment only: `ruamel` imports,
      MSYS `NtCreateDirectoryObject(...): 0xC0000022`, repo-root temp-dir ACL errors, and the
      checkout-path-dependent v14 test). Zero wave-caused failures remain.
- [x] Integration fixes without weakening tests: updated the stale legacy help assertions in
      `test_v12_flagship_ade.py` and `test_e2e_v7.py` to the new canonical `/swarm status` contract
      (Master Table intentionally no longer advertises `/swarm-status`), added the new `capabilities`
      action / `hive_scope` property to the cold-chat schema budget test (`44` props, still inside
      budget), and updated `test_v25_policies_facade.py`'s exact `CONFIG_CHOICES` set for the two new
      keys.
- [x] Doc truth — regenerated `docs/ARCHITECTURE.md` §2 last with
      `python scripts/verify_doc_truth.py --write`, and
      `test_v28_00_v27_residuals.py::test_doc_truth_gate_is_true_on_this_tree` passes.

**Residual deferrals (named, not silent).**

- The wave is `done` as landed capability, measured transitively by release CI run [50055656162](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/50055656162) at R1
  (`405e468`); landing commit `f892e7d` and this documentation commit have no own pushed run.
- **Dashboard room mode lacks `project_root` resolution:** the gateway room settings/`/say` path resolves
  `interaction_mode` from explicit payload/env/plugin config/runtime state but does not resolve a
  per-room `project_root` (or the project-scoped `.swarm/project.yaml` cascade) for room mode; wiring a
  room-scoped project root is a follow-up on the Board 2.0/room surface.
- The desktop Capability & Recipe Explorer mirrors the six intents and titles from
  `commands.HELP_INTENTS` in plain JS (enforced by `test_v28_06b_help_qol.py`); a future intent addition
  must update both sides together rather than sharing generated data.
- Legacy slash-command help copy (`/swarm-status help`) now renders the Master Table without advertising
  the alias; scripts that scraped the old `/swarm-status` usage line must use `/swarm status`.

### Wave 28.7 — Board 2.0: Inter-Agent `@mention` Bus, Scoped Channels, Side Huddles, Reactions & Live Interrupts

One landing commit `72c2732` on `v28-master`; this documentation commit follows it. New/extended code:
`packages/plugin/store_schema.py` (additive schema v10 at this wave, up from v9; Wave 28.8 later bumps it to v11: `message_reactions` table,
`messages.thread_kind`/`mentions_json`/`cc_mentions_json`/`read_by_json`/`acted_by_json` columns and
channel/thread indexes), `packages/plugin/_bus/messaging.py` (mention/cc grammar, board channels,
side huddles, reactions, delivery state, contract status, wrap synthesis), `packages/plugin/_tools/messaging.py`,
`packages/plugin/_runner/wake_steer.py`, `packages/plugin/_board/{base_slices,artifacts_board,watermarks}.py`,
`packages/plugin/_tools/confinement.py`, `packages/plugin/commands.py` (`/swarm wrap [--dry]`), and the
Mission Control Board 2.0 UI in `packages/desktop/src/08-board.js` (rebuilt `plugin.js`, `29` modules,
`v27.0.0`). Tests: `test_v28_07a_board_messaging.py` (`12` cases, `526` lines) and
`test_v28_07b_board_ui.py` (`4` cases, `333` lines). `LINEAGE_SCHEMA_VERSION` stays `2`; the version carriers
still read `27.0.0` and no tag/Release/catalog entry is cut.

- [x] Schema v10 migration is additive and idempotent: a v9 store upgrades in place to
      schema v10 (`23` tables at that landing), existing message rows keep their body with empty JSON defaults,
      and re-running `ensure_schema`/`ensure_v10_board_schema` leaves rows and version unchanged.
- [x] Mention grammar resolves explicit `to`/`mentions[]` plus inline `@tokens` (ignoring emails and code
      spans/fences) and separates **Action mentions** (coalesced wake) from **FYI `cc:` mentions** (inbox-linked,
      zero wake). `@all`, `@here`, `@judges`, `@pod:<label>`, `@ws:<slug>`, `@role:<skeleton>` and
      `@human`/authority aliases resolve against the live roster.
- [x] `discovery_alert` interrupts active sibling turns mid-turn through the wake/steer path with a
      `⚠️ Hold On!` priority directive; `ping` enforces one addressee and 1-turn semantics without resetting
      the callee's step; `handoff` carries `files[]` and `artifact_ids[]` as message attachments and preserves
      the original source path; `contract` approvals are counted from zero-token reactions (sender's own
      approval never counts) and addressed by per-root `board_seq`.
- [x] Scoped channels (`#general`, `#announcements`, `#contracts`, `#chore`, `#ws:<slug>`) normalize,
      auto-subscribe workstream members from allowed paths and channel posters/mentions, support an
      idempotent explicit `subscribe_channel`, and expose a subscribed-only inbox filter + channel catalog.
- [x] 2-agent side huddles enforce the two-party cap, default `huddle_max_turns = 4`, preserve `0` as
      unlimited (never coerced back to 4), and expose turn/remaining/full status to the board payload and UI.
      Fixed the `post_msg` parameter/function shadowing bug that broke every second huddle message.
- [x] Zero-token reactions (`ack`, `eyes`, `approved`, `veto`, `hold`) upsert per actor, compute
      Posted/Delivered/Acted delivery state from reactions, read receipts, acted marks, resolution and steer
      delivery, and a reaction-only mutation now advances both the room watermark/rev and the board slice rev.
- [x] `/swarm wrap` backend helper (`swarm_wrap_helper`) and command dispatch synthesize a 30s wrap-up
      summary and optionally post a pinned `status` card; concise vs technical `scope_log` rendering is
      covered by tests.
- [x] `_board/artifacts_board.py::_build_messages_slice` explicitly selects `thread_kind`, `mentions_json`,
      `cc_mentions_json`, `read_by_json` and `acted_by_json` and hydrates mentions, cc, reactions/counts,
      delivery state/badges, contract/handoff/huddle metadata for the Board UI without schema DDL duplication.
- [x] New wave tests, Python `3.11.15`:
      `python -m pytest packages/plugin/tests/test_v28_07a_board_messaging.py packages/plugin/tests/test_v28_07b_board_ui.py -q`
      -> `16 passed`.
- [x] Desktop rebuilt (`node packages/desktop/build.mjs`, `29` modules, `node --check OK`) and
      `node packages/desktop/tests/surface.test.mjs` -> `ALL CHECKS PASSED`,
      `node packages/desktop/tests/wave4c.test.mjs` -> `ALL WAVE 4C CHECKS PASSED`,
      `node packages/desktop/tests/browser_verify.mjs` -> `ALL BROWSER VERIFICATION CHECKS PASSED`
      (zero console/page errors).
- [x] Full suite, no `--deselect`, no `--basetemp`, Python `3.11.15`: `python -m pytest packages/plugin/tests -q`
      -> **`28 failed, 1805 passed, 18 skipped, 1 warning, 2 errors in 548.77s`** before the `§2`
      regeneration; the only wave-caused failure was the stale `§2` inventory gate (passing after
      regeneration), and the remaining `27 failed` / `2 errors` node IDs are identical to the `ef6d20a`
      baseline run (host-environment only: MSYS `NtCreateDirectoryObject(...): 0xC0000022`, repo-root
      temp-dir ACL errors, `ruamel`/import probes and the checkout-path-dependent v14 test). Zero wave-caused
      failures remain.
- [x] Schema-table reconciliation is additive: `test_schema_migration_v7.py` expects `23` tables matching
      `store_schema.ALL_TABLES`, and `test_v25_2_dual_db_lifecycle.py` expected schema version 10 at that landing.
- [x] Doc truth — regenerated `docs/ARCHITECTURE.md` §2 last with
      `python scripts/verify_doc_truth.py --write`, and
      `test_v28_00_v27_residuals.py::test_doc_truth_gate_is_true_on_this_tree` passes.

**Residual deferrals (named, not silent).**

- The wave is `done` as landed capability, measured transitively by release CI run [50055656162](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/50055656162) at R1
  (`405e468`); landing commit `72c2732` and this documentation commit have no own pushed run.
- Board delivery `Delivered` is derived from inbox read receipts/reactions/steer delivery; there is no
  separate board-view read-receipt write endpoint yet, so a message read only in the dashboard stays at
  `Posted` until a receipt or reaction lands.
- Huddle turn counts/caps are hydrated in `_build_messages_slice` from messages + `runtime_kv`; there is no
  separate huddle-close command, so a huddle remains readable after its cap is reached.
- `/swarm wrap` posts the pinned wrap-up status card and returns the synthesis; the `.swarm/brain/HANDOVER.md`
  shift-end file write remains a later handover/pause wave item.

### Wave 28.8 — Orchestration 2.0: coupling-aware topology, first-class workstreams, contracts, shared context, bounty board and `@chore`

Integrated as merge `c8314b3` of pod commit `95069cb` (based directly on `4675e58`, no conflicts). Additive
schema v11 adds the `workstreams` table and indexes (`24` tables in `ALL_TABLES`; `LINEAGE_SCHEMA_VERSION`
stays `2`). New modules: `_bus/workstreams.py`, `_bus/profiles.py`, `_protocols/bounty_board.py`,
`_runner/shared_context.py`, `_runner/chore_crew.py`, `_runner/outer_loop.py` (post-wave hook),
`_board/workstreams.py`, plus projections/watermarks and `routes_write.py` additions.

- [x] Wired surfaces in this segment: `/swarm land --workstream <slug>` and `/swarm chore <mode>` in
      `commands.py`; open-bounty completion + sibling cancellation and the post-wave chore sweep in
      `_runner/outer_loop.py`; the shared Turn-0 context pack in `_runner/work_packet.py`; board
      projection/watermark invalidation; desktop Overview workstreams panel (`07b-overview-workstreams.js`,
      `07c-overview-panels.js`) with `plugin.js` rebuilt (`29` modules, `node --check OK`).
- [x] New wave tests, Python `3.11.15`:
      `python -m pytest packages/plugin/tests/test_v28_08_orchestration_v2.py -q` -> `14 passed`.
- [x] Desktop checks at integration head: `node packages/desktop/tests/surface.test.mjs` ->
      `ALL CHECKS PASSED`; `wave4c.test.mjs` -> `ALL WAVE 4C CHECKS PASSED`; `browser_verify.mjs` ->
      `ALL BROWSER VERIFICATION CHECKS PASSED`.
- [x] Schema reconciliation: `test_schema_migration_v7.py` expected `24` tables at Wave 28.8; housekeeping
      migrations were updated for the schema version then in force (v11), later raised to `SCHEMA_VERSION == 12`
      with `25` tables by Waves 28.10/28.16.
- [x] Integration fix `afa1c30`: the shared Turn-0 workspace context pack is skipped when
      `is_blinded=True`, so blinded breaker/judge packets no longer leak the workspace file tree or
      excerpts (caught by CI at `9b3aa80` in `test_v16_board_state_caps_work_packet_and_skill_lockstep`).

**Deferred segments (named, not silent).** Contract/bounty command/UI surfaces beyond the core harness are
not wired yet; the workstream/bounty logic is verified by unit tests, not by a real-model live lab.

### Wave 28.11 — 4-posture verification, co-evolving rubrics, anti-slop, forensics and the stdlib document auditor

Integrated as merge `5930574` of pod commit `94a4d04` (based on `ef6d20a`; branch touched only new files and
`_oracles/builtins.py`, merged cleanly). New modules: `_oracles/postures.py`, `rubric_gen.py`,
`anti_slop.py`, `forensics.py`, `prose_math.py`, `doc_file_auditor.py`, `_spaces/voice_distiller.py`.

- [x] `_oracles/builtins.py` registers the posture/rubric/anti-slop/forensics/prose-math/doc-auditor oracles;
      the doc auditor is pure stdlib (`xlsx`/`docx`/`pptx`/`csv`/`html`).
- [x] New wave tests, Python `3.11.15`:
      `python -m pytest packages/plugin/tests/test_v28_11a_verification_docs.py -q` -> `28 passed`.

**Deferred segments (named, not silent).** `/swarm learn-voice` CLI, posture selection in the runner loop, and
the command/desktop surfaces for rubric cards and forensics evidence badges are not wired in this segment.

### Wave 28.12 — SSH devbox, SE partitioner/TDD/PR autopilot, IaC outbox and compose leases

Integrated as merge `9a1e204` of pod commit `6e8f030` (based on `ef6d20a`; new packages only, merged
cleanly). New `_devops/` (`ssh_devbox.py`, `iac_guard.py`, `container_lease.py`) and `_se/`
(`symbol_graph.py`, `tdd_gate.py`, `pr_autopilot.py`) cores plus seven `packages/plugin/skills/swarm/workflows/`
YAML recipes.

- [x] New wave tests, Python `3.11.15`:
      `python -m pytest packages/plugin/tests/test_v28_12a_se_ssh_devops.py -q` -> `10 passed`.

**Deferred segments (named, not silent).** Command/tool/hook wiring for the SSH devbox loop, red-first TDD and
PR autopilot gates, and the Docker/IaC lease surfaces is deferred to a surface segment; these modules are
pure core helpers today.

### Wave 28.17 — SkillsBench L3 skill standard, surgical router and paired eval core

Integrated as merge `9061b65` of pod commit `1852d24` (based on `ef6d20a`; new files only, merged cleanly).
New modules: `_spaces/crystallizer.py` (L3 skill linter/export), `_spaces/skill_router.py` (surgical top-N
routing), `_oracles/paired_eval.py` (paired skill/mode ablation receipts and promotion gate). A follow-up
integration fix `5f48c12` threads an explicit `sort_keys=False` through `_host/sdk_compat.yaml_safe_dump` and
`_spaces/_common.yaml_dump_text` so the crystallizer's frontmatter key order is host-independent.

- [x] New wave tests, Python `3.11.15`:
      `python -m pytest packages/plugin/tests/test_v28_17a_skillsbench_eval.py -q` -> `15 passed, 1 failed`.
      The single failure is `test_paired_eval_real_evidence_cmd_distinguishes_arm_env`, whose nested shell
      probe hits this host's MSYS `NtCreateDirectoryObject(...): 0xC0000022` fatal error; it is host-only and
      reproduces on the unmerged pod branch.

**Deferred segments (named, not silent).** `/swarm crystallize` and `/swarm eval` commands, tool/hook
wiring into `submit`/verification, and the skill-eval desktop surface are not wired in this segment.

### Wave 28.13 — Compiled `.swarm/wiki/` institutional memory and metacognitive self-healing core

Integrated as merge `4b7999e` of pod commit `3ae5b03` (based on `ef6d20a`; branch added new files and
extended `_spaces/__init__.py`, merged cleanly). New modules: `_spaces/wiki.py` (locked seven-page
`.swarm/wiki/`, `taste.md`) and `_spaces/apprentice.py` (contradiction alerts, extract cache, mid-flight
recruitment, orthogonal pivot, silent apprentice).

- [x] New wave tests, Python `3.11.15`:
      `python -m pytest packages/plugin/tests/test_v28_13a_wiki_selfhealing.py -q` -> `15 passed`.

**Deferred segments (named, not silent).** Wiring into `_runner/outer_loop.py`, `_bus/autonomic.py`, command
verbs and desktop surfaces lands in a later segment; `apprentice.py` is a pure core module today.

### Wave 28.15 — Anti-entropy hygiene core

Integrated as merge `03643a4` of pod commit `8ffe85b` (based on `ef6d20a`; new package only, merged
cleanly). New `_hygiene/` package: `_common.py`, `canonicalizer.py`, `horizon_filter.py`,
`budget_compactor.py`, `repo_janitor.py`, `health_doctor.py`, `ref_fsck.py`.

- [x] New wave tests, Python `3.11.15`:
      `python -m pytest packages/plugin/tests/test_v28_15a_hygiene_core.py -q` -> `11 passed`.

**Deferred segments (named, not silent).** `/swarm hygiene` command registration, the close-time repo-litter
hook and live memory-guard integration are deferred; the package is exported but not yet bound to surfaces.

### Wave 28.9 — 12 canonical orchestration topologies and `CriticalSteps` telemetry

Integrated as merges `482bd08` (28.9A pod `287cc6a`) and `0dd0fb6` (28.9B pod `a3ec9de`); no schema
change. 28.9A adds `_protocols/topologies.py` (the 12 topologies over one node/edge/stage plan model plus
`critical_steps`, `total_steps` and `parallel_speedup_factor`) and `_protocols/magentic_ledger.py` (dual-ledger
manager). 28.9B wires selection/telemetry into `_runner/outer_loop.py`, `_board/graph_timeline.py`,
`/swarm --mode` in `commands.py`, and the desktop Overview chrome (`07a-overview-chrome.js`, bundle rebuilt).

- [x] New wave tests, Python `3.11.15`:
      `python -m pytest packages/plugin/tests/test_v28_09a_topologies.py packages/plugin/tests/test_v28_09b_topologies_wiring.py -q` -> `112 passed`.
- [x] Desktop bundle rebuilt with `node packages/desktop/build.mjs`; `surface.test.mjs` / `wave4c.test.mjs` /
      `browser_verify.mjs` -> all checks passed.

**Deferred segments (named, not silent).** Real-model live-lab proof across all 12 topologies is deferred;
the plan, telemetry, command flag, board timeline and Overview badge are unit-verified today.

### Wave 28.10 — dynamic role casting, workflow engine and blind-round dissent core

Integrated as merge `7cf4a5a` of pod `45445e1`. Adds `_protocols/casting.py` (five immutable capability
skeletons with domain personas confined to them), `_protocols/workflow_engine.py` (over the v27 `TOPO-10`
normalizer for `.swarm/workflows/*.yaml`), and `_protocols/dissent_guard.py`; extends `_bus/reviews.py`
(commit-before-read blind rounds, protected minority dissent box, anti-fold flip gate) and `_bus/steps_dag.py`.
Additive `reviews` columns (`blind_round`, `protected_dissent`, `commitments_json`, `dissents_json`) land in
`store_schema.py` and remain in the final schema v12.

- [x] New wave tests, Python `3.11.15`:
      `python -m pytest packages/plugin/tests/test_v28_10a_casting_workflows.py -q` -> `11 passed`.

**Deferred segments (named, not silent).** Runner/command/desktop surfaces for workflow YAML execution,
casting personas and blind-round dissent receipts are deferred; `workflow_engine`/`dissent_guard` are
exported cores today.

### Wave 28.14 — `ASI06` trust tiers, swarmpack quarantine and pre-flight cost shield

Integrated as merge `dc4e8bf` of pod `33e8130`. `_bus/memory_artifacts.py` adds trust tiers/fencing for
facts, `_spaces/wiki.py` adds behavioral-write guards, `_spaces/packs.py` adds pack scanning/quarantine
and owner approval, `playbooks.py` quarantines untrusted rules until human sign-off, and
`_hooks/telemetry_budget.py` adds the pre-flight cost projection + `confirm_above_usd` prompt. No
`SCHEMA_VERSION` bump in this pod (`facts` trust / playbook columns are local additive migrations).

- [x] New wave tests, Python `3.11.15`:
      `python -m pytest packages/plugin/tests/test_v28_14a_asi06_security.py -q` -> `8 passed`.

**Deferred segments (named, not silent).** `preflight_spend_shield` launch-hook wiring and `/swarm`
pack-approval/trust command surfaces are deferred.

### Wave 28.16 — Steward Guild RSI core and schema v12

Integrated as merge `b067490` of pod `332a5e0`. Final schema is `SCHEMA_VERSION = 12` (`LINEAGE_SCHEMA_VERSION = 2`):
the v11→v12 migration adds the `rsi_mutations` canary ledger (`25` tables in `ALL_TABLES`) and preserves the
Wave 28.10 `reviews` columns; schema/migration tests were reconciled to `12` / `25`. Adds six steward
profiles in `_policies/profiles.py` and the `_stewards/` package (`warden`, `canary_ledger`, `fault_locator`,
`dispatcher`, `kaizen`, `cartographer`, `coach`, `calibrator`, `alchemist`), with the `<= 3%` budget share and
3-run canary auto-revert.

- [x] New wave tests, Python `3.11.15`:
      `python -m pytest packages/plugin/tests/test_v28_16a_steward_guild_rsi.py -q` -> `14 passed`.

**Deferred segments (named, not silent).** Scope-close/plugin-hook registration for `dispatcher` and
CLI/desktop surfaces for steward proposals are deferred; the guild core is unit-verified.

### Wave 28.18 — AX v2 core (28.18A only)

Integrated as merge `84cc8a7` of pod `0765d14` (28.18A). Adds `_runner/packets/*` (six seat packet composers
and the compaction-proof Active Seat Capsule), wires them into `_runner/work_packet.py`, adds compound
1-turn `hive_submit` (artifacts/facts/checklist/handoff), `hive_task(action='request_helper')`, Loose-In v2
coercion with `fix_example` JSON errors, and seat micro-schemas while preserving exactly 9 tools.

- [x] New wave tests, Python `3.11.15`:
      `python -m pytest packages/plugin/tests/test_v28_18a_ax_tools_v2.py -q` -> `9 passed`.

**Deferred segments (named, not silent).** CLI/desktop surfaces for middleware, Outbox staging and
skills are deferred, along with a visual Outbox tray (Wave 28.20); the 28.18A core and 28.18B segments
are both unit-verified below.

### Wave 28.18B — `tool_request` middleware, outbox staging, log distillation and L3 skills v2

Integrated as merge `80fa5c3` of pod `a28809f` (28.18B). Adds `_hooks/middleware.py` (`tool_request`
middleware: pre-guardrail path virtualization from `project_root` into the caller's worktree,
role-as-tool repair into `hive_spawn`, bounded in-RAM `middleware_trace`), stages mutating IaC terminal
commands into `<project_root>/.swarm/outbox/` with a non-error `staged_in_outbox` confirmation (and a
pre-tool blocking fallback), spills terminal outputs above `log_spill_threshold_chars` (default `12000`,
`0 = off`) to `$SWARM_LEASE_DIR/raw_logs/cmd_<seq>.log` with a `<= 3 KB` failure digest, restores the
Active Seat Capsule in the post-compaction context, and ships read-only namespaced `ctx.register_skill`
skills v2 with 10 L3 reference cards. Registration is fail-safe when the host has no
`register_middleware`.

- [x] New wave tests, Python `3.11.15`:
      `python -m pytest packages/plugin/tests/test_v28_18b_middleware_skills.py -q` -> `9 passed`.
- [x] Combined 28.18 tests, Python `3.11.15`:
      `python -m pytest packages/plugin/tests/test_v28_18a_ax_tools_v2.py packages/plugin/tests/test_v28_18b_middleware_skills.py -q`
      -> `18 passed`.

**Deferred segments (named, not silent).** CLI/desktop surfaces for the middleware trace, Outbox
entries and skills remain deferred; the visual Outbox tray is Wave 28.20.

### Wave 28.19 — Radix 3-strata cross-agent prefix caching

Integrated as merge `4f0f76a` of pod `60b4134` (28.19). Adds `_runner/packets/radix.py` with the
byte-ordered three strata: Stratum 0 (canonical sorted-key compact `hive_*` tool-schema JSON from
`schemas.py` plus a fixed base system block, identical for every seat), Stratum 1 (`PINNED.md`,
`NORTH_STAR.md`, shared scope vision and the Turn-0 workspace context pack, free of timestamps/UUIDs/
live counters), and Stratum 2 (agent seat/objective/COMPASS tail). Adds `RADIX_SCHEMA_VERSION = 1`
and canonical schema JSON/digest helpers in `schemas.py`, a provider-gated sticky scope cache-affinity
hint in `_runner/hermes_bridge.py`, warm-teammate wake preference inside the cache TTL in
`_runner/wake_steer.py`, `cross_agent_prefix_share_pct` / `prefill_tokens_saved` telemetry in
`_board/telemetry_shared.py`, and the matching HUD block in `packages/desktop/src/05a-telemetry-hud.js`.
No DDL is added: `SCHEMA_VERSION` stays `12` with `25` tables in `ALL_TABLES`.

- [x] New wave tests, Python `3.11.15`:
      `python -m pytest packages/plugin/tests/test_v28_19_radix_prefix_caching.py -q` -> `7 passed`
      (includes 16 heterogeneous agents sharing `>= 90%` prefix chars, provider-gated affinity, warm
      wake preference and prefix telemetry).
- [x] Desktop bundle rebuilt with `node packages/desktop/build.mjs` (`29` modules, `node --check OK`);
      the rebuilt `plugin.js` is byte-identical to the merged bundle.

**Deferred segments (named, not silent).** Live provider/model prefix-cache execution and
backend-measured latency/token savings are deferred (the affinity hint is provider-gated and the
telemetry is locally observed); CLI surfaces for prefix telemetry are deferred.

### Wave 28.20 — Zero-fatigue review UX, interactive diff workbench and visual outbox

Integrated as merge `61b1ff2` of pod `11bd802` (28.20). Adds `_bus/verification.py` anti-gold-plating
gate (parks out-of-scope files and prose bloat into `parked_followups[]`) and 🔴/🟡/🟢 attention-zone
receipts, `_bus/governance.py` + `dashboard/routes_write.py` owner-authenticated inline diff comments,
`inline_edit` quick-edit landing with conflict 409, visual Outbox card batch approve/override with
compensating descriptors and idempotent `/swarm undo --external`, `_tools/scope_lifecycle.py` receipt
grouping, and the desktop review/outbox surfaces in `04-markdown.js`, `07f-reversibility.js`,
`11-panel.js` and `18-outbox.js`.

- [x] New wave tests, Python `3.11.15`:
      `python -m pytest packages/plugin/tests/test_v28_20_review_ux_and_outbox.py -q` -> `9 passed`.
- [x] Desktop bundle rebuilt in `e6ae282` after the merge (see integration section).

**Deferred segments (named, not silent).** The desktop caller `POST /artifact/inline-edit` is backed
by `routes_write`'s owner-authenticated inline-edit handler, but that standalone route is not mounted
in `plugin_api.py` (only the `/say` `inline_edit` action is exposed); CLI surface wiring landed in
the surface-wiring merge `a473add` (see *Surface wiring*).

### Wave 28.21 — Native single-user surfaces (28.21A backend + 28.21B UI)

Integrated as merges `3edaffc` of pod `7494e95` (28.21A) and `3b2a185` of pod `341b22d` (28.21B).
28.21A adds the authenticated `GET /ui` shell (`dashboard/standalone_ui.py`), scoped messaging cards
(`_host/messaging_cards.py`), 8-hook Kanban sync (`_host/kanban_sync.py`), sandbox backends
(`_host/sandbox_burst.py`), cross-profile repo lock in `_bus/lineage.py`, RPC/CLI/hook wiring in
`__init__.py` and `plugin.yaml`, and `en`/`ar` RTL locale packs with installer parity (`scripts/install.py`).
28.21B adds the standalone `/ui` mount, lazy tabs, keyboard a11y, live settings reload and EN/AR RTL UI
across `packages/desktop/src/*` (`build.mjs`, `00-rtl`, `01-state`, `07a-overview-chrome`,
`10z-keyboard`, `11-panel`, `12-styles`, `13-i18n`, `13b-settings`, `13c-standalone`, `14-index`).
Integration fix `fe58088` wires the two new `plugin.yaml` config keys (`sandbox_backend`,
`cross_profile_repo_lock`) into runtime-state/policies defaults+choices, feature-catalog entries and
updates `/ui` in the route-inventory expectations. No DDL: `SCHEMA_VERSION = 12`, `25` tables and
`LINEAGE_SCHEMA_VERSION = 2` are unchanged.

- [x] New wave tests, Python `3.11.15`:
      `python -m pytest packages/plugin/tests/test_v28_21a_native_surfaces.py tests/test_v28_21b_ui.py -q`
      -> `15 passed, 1 skipped` (skip: hermes-agent cron blueprint catalog is not importable locally).
- [x] Desktop bundle rebuilt in `e6ae282` (`node packages/desktop/build.mjs` -> `32` modules,
      `node --check OK`); `surface.test.mjs`, `wave4c.test.mjs` and `browser_verify.mjs` -> all pass.

**Deferred segments (named, not silent).** Locale packs parse with 24 matching keys per locale and
`_verify_locale_packs` is clean, but the host-side locale key warning remains to reconcile; CLI
surface wiring landed in the surface-wiring merge `a473add` (see *Surface wiring*).

### Surface wiring — deferred CLI verbs and `hive_review` commit/flip

Integrated as merge `a473add` of `c3a292b` (branch `wave/surface-wiring`, preserved) with `--no-ff`
and zero conflicts. `packages/plugin/commands.py` wires the deferred CLI verbs (`/swarm split`,
`watch-pr`, `save-workflow`, `hygiene`, `learn-voice`, `crystallize`, `eval`, `onboard`,
`import-memory`, `evolution`, `/swarm undo --external`); `_tools/collab.py` adds the
`hive_review(action='commit')` commitment surface, `blind_round`/`protected_dissent` open parameters
and Round-2 flip falsifier/evidence justification fields. Commit `c46adba` adds the missing `commit`
value to the `HIVE_REVIEW` schema action enum and keeps the cold-chat diet `EXPECTED_ACTIONS`
contract in lockstep. No DDL: `SCHEMA_VERSION = 12`, `LINEAGE_SCHEMA_VERSION = 2` and `25` tables in
`ALL_TABLES` are unchanged.

- [x] New surface tests, Python `3.11.15`:
      `python -m pytest packages/plugin/tests/test_v28_surface_wiring.py -q` -> `9 passed`.
- [x] Focused wave + schema tests, Python `3.11.15`:
      `python -m pytest packages/plugin/tests/test_v28_surface_wiring.py packages/plugin/tests/test_v28_06b_help_qol.py packages/plugin/tests/test_v27_wave32_cold_chat_diet.py packages/plugin/tests/test_v90_google_craft.py packages/plugin/tests/test_v28_18a_ax_tools_v2.py packages/plugin/tests/test_v28_18b_middleware_skills.py packages/plugin/tests/test_v28_19_radix_prefix_caching.py packages/plugin/tests/test_v28_20_review_ux_and_outbox.py packages/plugin/tests/test_v28_21a_native_surfaces.py tests/test_v28_21b_ui.py -q`
      -> `89 passed, 1 skipped`.
- [x] Desktop: `node packages/desktop/build.mjs` -> `32` modules, `node --check OK`, `plugin.js`
      unchanged; `node packages/desktop/tests/surface.test.mjs` -> `ALL CHECKS PASSED`;
      `node packages/desktop/tests/wave4c.test.mjs` -> `ALL WAVE 4C CHECKS PASSED`;
      `node packages/desktop/tests/browser_verify.mjs` -> `ALL BROWSER VERIFICATION CHECKS PASSED`.
- [x] Full suite at code head `c46adba`, no `--deselect`, no `--basetemp`, Python `3.11.15`:
      `python -m pytest packages/plugin/tests -q` -> **`30 failed, 2093 passed, 19 skipped, 1 warning
      in 599.96s`** (plus `2` baseline-common errors). Baseline `76d9230` full suite in a clean
      worktree, same interpreter and command: **`29 failed, 2085 passed, 19 skipped, 1 warning in
      645.37s`** (plus the same `2` errors). Classification: the only head-only failure is
      `test_v28_00_v27_residuals.py::test_doc_truth_gate_is_true_on_this_tree` on the stale `§2`
      inventory, which passes after the `--write` regeneration below; every other failure/error is
      baseline-identical (host MSYS/git probes, sandbox/temp ACL and pre-existing suite-order
      interactions), and the pass delta is exactly the `9` new surface-wiring cases.
- [x] Schema/doc truth: no DDL (`SCHEMA_VERSION = 12`, `LINEAGE_SCHEMA_VERSION = 2`, `25` tables);
      `docs/ARCHITECTURE.md` §2 regenerated last with `python scripts/verify_doc_truth.py --write`;
      `scripts/verify_doc_truth.py` -> `doc truth: OK`.

### Integration verification (live-lab fix waves: live-fix1 + live-fix2)

- [x] Both live-lab fix branches cherry-picked onto `v28-master` from `c7916c2` as separate commits with
      zero conflicts; branches preserved, `master` and tags untouched: `3c918e7` (`wave/live-fix1`
      `354a317`) binds live seat sessions to their swarm scope (`_bus/roster.py`, `_hooks/lifecycle.py`,
      `_hooks/session_maps.py`, `_runner/spawn.py`) and resumes the coordinator on seat progress
      (`_runner/child_turn.py`, `_runner/wake_steer.py`); `57eceb6` (`wave/live-fix2` `014aa61`) adds the
      plugin-side gateway active-work lease heartbeat (`_watchdog/service.py`), the config-path adapter
      (`_hooks/config.py`) and live history/archive counts (`_bus/archive.py`, `_hooks/state.py`,
      `_tools/scope.py`).
- [x] New live-fix tests, Python 3.11.15:
      `python -m pytest packages/plugin/tests/test_v28_livefix1_binding_resume.py packages/plugin/tests/test_v28_livefix2_gateway_config_history.py -q`
      -> `8 passed`.
- [x] Integration fix `3541c60`: refreshed `PRIVATE_BASELINE` in
      `packages/plugin/tests/test_v28_22_marketplace_compliance.py` for the live-fix1 seam (two shifted
      `_hooks/lifecycle.py` line numbers plus the guarded
      `_runner/spawn.py:702 agent.subagents.sessions.stored_child_session` fallback); focused run
      `python -m pytest packages/plugin/tests/test_v28_22_marketplace_compliance.py packages/plugin/tests/test_v28_livefix1_binding_resume.py packages/plugin/tests/test_v28_livefix2_gateway_config_history.py -q`
      -> `21 passed`.
- [x] Full suite at code head `57eceb6` (before the `§2` regeneration), no `--deselect`, no `--basetemp`,
      Python 3.11.15: `python -m pytest packages/plugin/tests -q --tb=short` -> `7 failed, 2217 passed,
      19 skipped, 1 warning in 1820.85s`. Baseline `c7916c2` in a clean worktree, same interpreter and
      command -> `2 failed, 2214 passed, 19 skipped, 1 warning in 1860.33s`. Classification: both baseline
      failures (`test_v25_ops_recovery.py::test_missing_yaml_override_is_typed_not_silent`,
      `test_v27_wave2c_domain_visual_oracles.py::test_visual_helper_reports_a_missing_asset_as_a_warning_not_a_failure`)
      reproduce identically at `c7916c2` (host/order-only, not regressions); the five head-only failures
      are all integration artifacts: `test_v28_22_marketplace_compliance.py::test_private_core_import_audit_is_exact_and_guarded`
      (fixed in `3541c60`) and the four stale-`§2` doc-truth failures
      (`test_v28_00_v27_residuals.py::test_doc_truth_gate_is_true_on_this_tree`,
      `test_swarmbench.py::test_scenario[scenario_46]`,
      `test_swarmbench.py::test_records_roll_up_into_a_tagged_run_receipt`,
      `test_v28_23b_rows_37_46.py::test_pod_scenario_passes_with_zero_gaps_and_redacted_record[row_46]`),
      which pass after the `verify_doc_truth.py --write` regeneration below. No other regression; the pass
      delta is the 8 new live-fix cases.
- [x] Desktop: neither wave touched `packages/desktop/`, so no rebuild was needed;
      `node packages/desktop/tests/surface.test.mjs` -> `ALL CHECKS PASSED`;
      `node packages/desktop/tests/wave4c.test.mjs` -> `ALL WAVE 4C CHECKS PASSED`;
      `node packages/desktop/tests/browser_verify.mjs` -> `ALL BROWSER VERIFICATION CHECKS PASSED`.
- [x] Schema/doc truth: no DDL (`SCHEMA_VERSION = 12`, `LINEAGE_SCHEMA_VERSION = 2`, `25` tables in
      `ALL_TABLES` unchanged; version carriers stay `27.0.0`); `docs/ARCHITECTURE.md` §2 regenerated last
      with `python scripts/verify_doc_truth.py --write`; `scripts/verify_doc_truth.py` -> `doc truth: OK`.
- [ ] **Host gateway idle boundary remains:** `_watchdog/service.py` records an advisory plugin-side
      active-work lease (`active-work-lease.json`, TTL default 180 s), but Hermes 1.0.x
      `gateway/run_idle_exit.py::busy_reason()` holds an auto-started gateway only for host-owned signals
      and `PluginContext` exposes no public active-work lease/keepalive API, so the idle probe cannot see a
      live swarm seat yet. The lease is status/support visibility until the host adds a public
      activity-lease seam.
- [x] **Real-model WSL live-lab rerun PASS:** `docs/v28/live-lab-report.md` records the PASS run on
      the `ee0167b` tree (persistent gateway + attached owner client): scope opened, seat bound to
      scope with zero `no_scope` errors, builder and verifier steps done, verifier independent PASS,
      coordinator resumed after seat progress, scope closed `verified=true`, deliverable hash-matched.
      The host gateway idle boundary below remains an advisory-lease limitation and the PASS run uses
      the documented manual persistent-gateway mechanism. **Release `0.28.0`:** the version lockstep
      is integrated in release commit R1 on `v28-master` (see *Release integration — 0.28.0* below);
      wave rows 28.23 and 28.23B are marked `done` with the release commit's green CI run.

### Integration verification (wave 28.23B SwarmBench 46 + live lab PASS)

- [x] Merged in order onto `v28-master` from `4f90dda` with `--no-ff` merge commits:
      `73922fb` (wave/28.23b-1, pod `683b9d4`), `07d4e32` (wave/28.23b-2, pod `ac18ce5`),
      `5b39343` (wave/28.23b-3, pod `aa5d020`) and `58bae04` (wave/28.23-live-lab, pod `90ef2a6`).
      Zero textual conflicts; branches preserved; `master` and tags untouched.
- [x] Integration commit `3a7876f`: registered all `s16`–`s46` scenarios in
      `packages/plugin/tests/swarmbench/scenarios/__init__.py` (46 entries, numbers 1–46), bumped
      `record.MAX_SCENARIO = 46`, updated plan-row/wave-5/receipt tests for the 46-row suite and
      added `docs/v28/receipts/` (receipt + 46 sidecars). Test-harness-only fixes: row 15 ignores
      host `tools.*` desktop tool modules loaded by the Hermes registry; row 32 fixture id
      `task-1` -> `job-1` to avoid the `sk-` provider-literal false positive.
- [x] Targeted tests, Python `3.11.15`:
      `python -m pytest packages/plugin/tests/test_v28_23b_rows_16_25.py packages/plugin/tests/test_v28_23b_rows_26_36.py packages/plugin/tests/test_v28_23b_rows_37_46.py -q`
      -> `37 passed`; `python -m pytest packages/plugin/tests/swarmbench/test_receipt_redaction.py packages/plugin/tests/swarmbench/test_swarmbench.py -q -k "receipt or archived or partial"`
      -> `23 passed, 1 skipped` (legacy v27 receipt tests plus the new v28 receipt).
- [x] Full 46-row SwarmBench at code head `3a7876f`:
      `python packages/plugin/tests/swarmbench/runner.py --receipts docs/v28/receipts --tag v28.23b-46`
      -> **46/46 PASS, 0 failed, 0 production gaps**, receipt
      `docs/v28/receipts/swarmbench-v28.23b-46-3a7876f.json` (`tag_commit` empty: `v28.23b-46` is
      a label, not a git tag; `git_describe = v0.26.0-109-g3a7876f`).
- [x] Real-model WSL live lab: the earlier run recorded **FAIL** (seat-to-scope binding `no_scope`,
      steps stuck `pending`, coordinator stopped while its seat ran, auto-started gateway exited
      mid-run); live-fix1/live-fix2 (`3c918e7`, `57eceb6`) fixed those defects and the rerun recorded
      in `docs/v28/live-lab-report.md` is **PASS** on the `ee0167b` tree (persistent gateway +
      attached client; scope closed `verified=true`, deliverable hash-matched).
- [x] CI run `49993847699` at `231e404` was red on the three `test` legs with three Linux/macOS-only
      failures, all fixed in `52fc09e`: `test_swarmbench.py::test_records_carry_no_host_paths_or_usernames`
      and `test_v28_23b_rows_37_46.py[row_46]` saw a `/home/runner/...` path after a JSON-escaped `\n`
      in embedded command output (redactor now accepts escaped-newline path starts);
      `test_v28_23b_rows_16_25.py[scenario_16]` hit the process-global first-edit LRU already
      populated by the earlier `test_swarmbench.py::scenario_16` run with the same deterministic
      scope/step id (scenario clears that key before asserting). Neither is a production change.
- [x] Schema/doc truth: no DDL (`SCHEMA_VERSION = 12`, `LINEAGE_SCHEMA_VERSION = 2`, `25` tables);
      `docs/ARCHITECTURE.md` §2 regenerated last with `python scripts/verify_doc_truth.py --write`;
      `scripts/verify_doc_truth.py` -> `doc truth: OK`.
- [x] **Version lockstep `0.28.0` prepared** on branch `wave/release-0.28.0` (cut from `ee0167b`):
      the carriers at the base read `27.0.0` (`0.27.1` release commit `c528c1c` is on `master`, not
      merged into `v28-master`) and were bumped to `0.28.0` in `plugin.yaml`, `pyproject.toml`, both
      `SKILL.md` files, `packages/desktop/.hermes-package.json`, the rebuilt `plugin.js` (32
      modules) and the Python fallbacks (`_policies/config.py`, `_bus/pool.py`, `_hooks/state.py`,
      `_board/room_auth.py`); `docs/v28/plugin-catalog-entry.yaml` pins `version: "0.28.0"` in R1
      (the catalog `sha` pin was filled with the real release commit R1 SHA in R2).

**Integration residuals (named, not silent).** The release commit R1 integrates the live-lab PASS
report and the `0.28.0` lockstep; wave rows 28.23 and 28.23B are marked `done`, measured by the
pushed 8/8-green release CI run [50055656162](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/50055656162) at R1 `405e468` (recorded in *Release integration — 0.28.0*
below). The real-model live lab is **PASS** on `ee0167b` (see *Integration verification (live-lab
fix waves)*); the host gateway idle boundary remains an advisory-lease limitation for auto-started
gateways, and catalog submission is not yet made.

### Integration verification (waves 28.22 → 28.23A)

- [x] Both pod branches merged in order onto `v28-master` from `ae6a6e6` with `--no-ff` merge commits:
      `94e9755` (wave/28.22, pod `be8394e`) and `056573b` (wave/28.23a, pod `243306c`). Both pods were
      based on `76d9230`; the only conflict was the generated `§2` block of `docs/ARCHITECTURE.md`,
      resolved by keeping the integration inventory and regenerating it last below. Branches preserved;
      `master` and all tags untouched.
- [x] New wave tests, Python `3.11.15`:
      `python -m pytest packages/plugin/tests/test_v28_22_marketplace_compliance.py packages/plugin/tests/test_v28_23a_packs_gallery.py -q`
      -> `20 passed, 1 skipped` (`12 passed, 1 skipped` marketplace compliance + `8 passed` gallery; the
      skip is the optional live host-CLI gate when no `hermes` binary is on the test PATH, matching the
      CI test job; the `host-doctor` job runs doctor/validate blocking).
- [x] Full suite at integration code head `056573b`, no `--deselect`, no `--basetemp`, Python `3.11.15`:
      `python -m pytest packages/plugin/tests -q` -> **`30 failed, 2113 passed, 20 skipped, 1 warning,
      2 errors in 645.58s`**. Baseline `ae6a6e6` full suite, same interpreter, environment and command:
      **`30 failed, 2093 passed, 19 skipped, 1 warning, 2 errors in 599.96s`**. Classification: the
      failing and erroring node-id sets are identical (host MSYS `NtCreateDirectoryObject` shell/git
      probes, sandbox path/network permission denials and pre-existing suite-order interactions); no
      wave-caused failures. The pass delta `2093 -> 2113` is exactly the `20` new wave cases, and the
      skip delta `19 -> 20` is the one live host-CLI test. After the `§2` regeneration below,
      `test_v28_00_v27_residuals.py::test_doc_truth_gate_is_true_on_this_tree` passes.
- [x] Desktop: `node packages/desktop/build.mjs` -> `plugin.js` unchanged; `surface.test.mjs` ->
      `ALL CHECKS PASSED`; `wave4c.test.mjs` -> `ALL WAVE 4C CHECKS PASSED`; `browser_verify.mjs` ->
      `ALL BROWSER VERIFICATION CHECKS PASSED` (the narrow 280px overflow check is intermittently flaky
      on this host, reproducing on baseline `ae6a6e6` too; both trees pass on retry).
- [x] Schema/doc truth: no DDL (`SCHEMA_VERSION = 12`, `LINEAGE_SCHEMA_VERSION = 2`, `25` tables in
      `ALL_TABLES`); `docs/ARCHITECTURE.md` §2 regenerated last with
      `python scripts/verify_doc_truth.py --write`; `scripts/verify_doc_truth.py` -> `doc truth: OK`.

**Integration residuals (named, not silent), reconciled post-release.** Wave rows 28.22 and 28.23
are `done` as landed capability, measured transitively by release CI run [50055656162](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/50055656162) at R1 `405e468`;
28.22's live host-CLI test is skipped locally and runs in CI `host-doctor`. Wave 28.23 landed 28.23A
here and 28.23B (`SwarmBench v28` 46/46, live-lab PASS on `ee0167b`, release version bump) later;
catalog admission (no catalog PR) and the plan's sign-off checklist remain open.

### Integration verification (waves 28.20 → 28.21A → 28.21B)

- [x] Merged in order onto `v28-master` from `2b830a2` with `--no-ff` merge commits: `61b1ff2`
      (wave/28.20, pod `11bd802`), `3edaffc` (wave/28.21A, pod `7494e95`) and `3b2a185` (wave/28.21B,
      pod `341b22d`). All three merged without textual conflicts; branches preserved; `master` and all
      tags untouched. Integration fixes: `e6ae282` rebuilds `packages/desktop/plugin.js` (auto-merge had
      mis-numbered the `18-outbox.js` module index) and `fe58088` wires the 28.21A config defaults,
      feature catalog and `/ui` route parity.
- [x] New wave tests at final code head, Python `3.11.15`:
      `python -m pytest packages/plugin/tests/test_v28_20_review_ux_and_outbox.py -q` -> `9 passed`;
      `python -m pytest packages/plugin/tests/test_v28_21a_native_surfaces.py tests/test_v28_21b_ui.py -q`
      -> `15 passed, 1 skipped`.
- [x] Full suite at code head `fe58088`, no `--deselect`, no `--basetemp`, Python `3.11.15`:
      `python -m pytest packages/plugin/tests -q` -> **`24 failed, 2092 passed, 19 skipped, 1 warning
      in 562.64s`**. Baseline `2b830a2` full suite in a clean worktree, same interpreter and command:
      **`24 failed, 2075 passed, 18 skipped, 1 warning in 554.82s`**. Classification:
      - The only head-only failure is
        `test_v28_00_v27_residuals.py::test_doc_truth_gate_is_true_on_this_tree` on the stale `§2`
        inventory; it passes after `verify_doc_truth.py --write` below.
      - Baseline's `test_v25_policies_facade.py::test_role_profile_objects_round_trip_through_capability_code`
        passes at the head — not a regression.
      - Every other failure is baseline-identical (23 failures: host MSYS
        `NtCreateDirectoryObject` shell/git probes, sandbox path/network permission denials, local
        Chromium visual-QA, and the pre-existing YAML-override/order interactions) — no new regressions.
      - The pass delta `2075 -> 2092` is the `18` new cases under `packages/plugin/tests` (`9` + `9`,
        including the one host skip); the `7` 28.21B UI cases live at `tests/test_v28_21b_ui.py` and are
        run separately above.
- [x] Desktop: `node packages/desktop/build.mjs` -> `32` modules, `node --check OK`;
      `node packages/desktop/tests/surface.test.mjs` -> `ALL CHECKS PASSED`;
      `node packages/desktop/tests/wave4c.test.mjs` -> `ALL WAVE 4C CHECKS PASSED`;
      `node packages/desktop/tests/browser_verify.mjs` -> `ALL BROWSER VERIFICATION CHECKS PASSED`.
- [x] Schema/doc truth: neither wave adds DDL — `SCHEMA_VERSION = 12`, `LINEAGE_SCHEMA_VERSION = 2`
      and `25` tables in `ALL_TABLES` are unchanged. `docs/ARCHITECTURE.md` §2 regenerated last with
      `python scripts/verify_doc_truth.py --write`; `scripts/verify_doc_truth.py` -> `doc truth: OK`.

**Integration closure (named, not silent).** Wave rows 28.20 and 28.21 are marked `done` on the green
pushed CI run `49960243374` at `76d9230` (8/8 jobs success); the remaining deferred segments are named
in their sections above, and the separate CLI/desktop surface wiring landed in `a473add` (see
*Surface wiring*).

### Integration verification (waves 28.18B → 28.19)

- [x] Both pod branches merged in order onto `v28-master` from `5f90586` with `--no-ff` merge
      commits: `80fa5c3` (wave/28.18b, pod `a28809f`) and `4f0f76a` (wave/28.19, pod `60b4134`).
      Both pods were based on `0765d14` and merged with zero conflicts; the `wave/28.18b` and
      `wave/28.19` branches are preserved. `master` and all tags were untouched.
- [x] New wave tests, Python `3.11.15`:
      `python -m pytest packages/plugin/tests/test_v28_18b_middleware_skills.py -q` -> `9 passed`;
      `python -m pytest packages/plugin/tests/test_v28_19_radix_prefix_caching.py -q` -> `7 passed`;
      `python -m pytest packages/plugin/tests/test_v28_18a_ax_tools_v2.py packages/plugin/tests/test_v28_18b_middleware_skills.py packages/plugin/tests/test_v28_19_radix_prefix_caching.py -q`
      -> `25 passed`.
- [x] Full suite at code head `4f0f76a`, no `--deselect`, no `--basetemp`, Python `3.11.15`:
      `python -m pytest packages/plugin/tests -q` -> **`3 failed, 2096 passed, 18 skipped, 1 warning
      in 1137.02s`**. Baseline `5f90586` full suite in a clean worktree, same command and interpreter:
      **`3 failed, 2080 passed, 18 skipped, 1 warning in 935.38s`**. Classification:
      - `test_v25_ops_recovery.py::test_missing_yaml_override_is_typed_not_silent` and
        `test_v27_wave2c_domain_visual_oracles.py::test_visual_helper_reports_a_missing_asset_as_a_warning_not_a_failure`
        fail on both baseline and integrated head — pre-existing full-suite order interactions in
        files untouched by these waves (not regressions).
      - `test_v28_00_v27_residuals.py::test_doc_truth_gate_is_true_on_this_tree` failed only on the
        stale `§2` inventory before regeneration; it passes after `verify_doc_truth.py --write` below.
      - `test_v25_policies_facade.py::test_role_profile_objects_round_trip_through_capability_code`
        failed on baseline `5f90586` but passes on the integrated head — not introduced here.
      - The pass delta `2080 -> 2096` is exactly the `16` new wave cases (`9` + `7`).
- [x] CI run `49930990049` at docs head `5984a48` was red on two legs and exposed two integration
      defects, both fixed in `7213474`:
      - macOS (`test_e2e_v7.py::test_wave3_self_explaining_prompts_and_swarm_command`): a folderless
        scope received an empty scaffold Turn-0 workspace pack in Stratum 1, pushing the coordinator
        packet over the `1200`-token bound on a longer runner temp path (`4806 // 4`). `7213474`
        only builds the shared pack when the scope has a `project_root`, so a folderless scope no
        longer emits a "no workspace files found" pack (`4752 -> 4495` chars locally).
      - Windows (`test_v28_08_orchestration_v2.py::test_first_class_workstreams_bindings_and_board_slice`):
        two workstreams created inside one coarse clock tick tied on `created_ts` and fell back to
        slug order (`['api','ui']` vs `['ui','api']`). `7213474` tie-breaks `workstream_list` by
        insertion order (`rowid`) so creation order is deterministic on every clock resolution.
- [x] Full suite at fix head `7213474`, no `--deselect`, no `--basetemp`, Python `3.11.15`:
      `python -m pytest packages/plugin/tests -q` -> **`2 failed, 2097 passed, 18 skipped, 1 warning
      in 949.97s`**. The only two failures are the baseline-common order interactions listed above
      (`test_v25_ops_recovery.py::test_missing_yaml_override_is_typed_not_silent`,
      `test_v27_wave2c_domain_visual_oracles.py::test_visual_helper_reports_a_missing_asset_as_a_warning_not_a_failure`);
      the doc-truth gate passes at this head.
- [x] Desktop: `node packages/desktop/build.mjs` -> `29` modules, `node --check OK`, rebuilt
      `plugin.js` byte-identical to the merged bundle; `node packages/desktop/tests/surface.test.mjs`
      -> `ALL CHECKS PASSED`; `node packages/desktop/tests/wave4c.test.mjs` -> `ALL WAVE 4C CHECKS
      PASSED`; `node packages/desktop/tests/browser_verify.mjs` -> `ALL BROWSER VERIFICATION CHECKS
      PASSED`.
- [x] Schema/doc truth: neither wave adds DDL — `SCHEMA_VERSION = 12`, `LINEAGE_SCHEMA_VERSION = 2`
      and `25` tables in `ALL_TABLES` are unchanged (`RADIX_SCHEMA_VERSION = 1` versions the
      canonical prompt-schema block, not the SQLite schema). `docs/ARCHITECTURE.md` §2 regenerated
      last with `python scripts/verify_doc_truth.py --write`; `scripts/verify_doc_truth.py` ->
      `doc truth: OK`.

**Integration closure (named, not silent).** Wave rows 28.18 and 28.19 are marked `done` on the green
pushed CI run `49936261340` at `2b830a2` (8/8 jobs success); the remaining deferred segments are named
in their sections above.

### Integration verification (waves 28.8 → 28.11 → 28.12 → 28.17 → 28.13 → 28.15)

- [x] All six pod branches fetched and merged in the required order onto `v28-master` from `4675e58`; no
      conflict needed manual resolution because the pods touched disjoint/new files (and 28.8 merged cleanly
      with 28.7's board work).
- [x] Combined new-wave tests: `python -m pytest packages/plugin/tests/test_v28_08_orchestration_v2.py
      packages/plugin/tests/test_v28_11a_verification_docs.py packages/plugin/tests/test_v28_12a_se_ssh_devops.py
      packages/plugin/tests/test_v28_17a_skillsbench_eval.py packages/plugin/tests/test_v28_13a_wiki_selfhealing.py
      packages/plugin/tests/test_v28_15a_hygiene_core.py -q` -> `93 passed, 1 failed` (the host-only MSYS
      `evidence_cmd` failure above).
- [x] Full suite at `9b3aa80`, no `--deselect`, no `--basetemp`, Python `3.11.15`:
      `python -m pytest packages/plugin/tests -q` -> **29 failed, 1898 passed, 18 skipped, 1 warning,
      2 errors in 520.62s**. `test_doc_truth_gate_is_true_on_this_tree` passes after the `§2` regeneration;
      the two extra MSYS `NtCreateDirectoryObject` shell probes
      (`test_doc_truth_cannot_call_a_shallow_ancestor_stamp_fabricated` and
      `test_paired_eval_real_evidence_cmd_distinguishes_arm_env`) reproduce on this host, and the remaining
      27 failures + 2 errors match the documented host baseline (temp-dir/repo-root ACL, `ruamel` imports and
      the checkout-path-dependent v14 test).
- [x] CI at `9b3aa80` (run `49880339244`) failed the three Ubuntu Python legs on one integration regression:
      `test_v16_north_star.py::test_v16_board_state_caps_work_packet_and_skill_lockstep` saw the new shared
      Turn-0 context pack leak `src/main.py` into a blinded work packet. Fixed in `afa1c30`; the focused test
      passes locally (`1 passed`), and the final-head CI run is the gate for the fix.
- [x] Doc truth: `docs/ARCHITECTURE.md` §2 regenerated last with
      `python scripts/verify_doc_truth.py --write`; `scripts/verify_doc_truth.py` -> `doc truth: OK`.
- [x] Desktop: `node packages/desktop/build.mjs` -> 29 modules, `node --check OK`; `surface.test.mjs`,
      `wave4c.test.mjs`, `browser_verify.mjs` -> all checks passed.

**Integration residuals (named, not silent), reconciled post-release.** These wave rows are `done` as
landed capability, measured transitively by release CI run [50055656162](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/50055656162) at R1 `405e468` (no own pushed
run at each landing SHA); pod surface segments listed above are deliberately deferred, not silently
missing.

### Integration verification (waves 28.9a → 28.9b → 28.10 → 28.14 → 28.18 → 28.16)

- [x] All six pod branches merged in the required order onto `v28-master` from `a2e9542` with `--no-ff`
      merge commits: `482bd08` (28.9a), `0dd0fb6` (28.9b), `7cf4a5a` (28.10), `dc4e8bf` (28.14),
      `84cc8a7` (28.18), `b067490` (28.16). No merge conflicts; the 28.10 `reviews` columns and the
      28.16 `rsi_mutations` table merge cleanly under final `SCHEMA_VERSION = 12` (`25` tables,
      `LINEAGE_SCHEMA_VERSION = 2`).
- [x] Integration fix `16b1e49`: 28.9b's `load("_runner.outer_loop")` leaves a placeholder
      `pkg._runner` in `sys.modules`, which made 28.18a's `loop_driver` import fail on
      `from ._runner import EXPORTS` when the new-wave files ran together. `_kit.load` now drops
      placeholder subpackages for every plugin subpackage before importing a real package.
- [x] Combined new-wave tests, Python `3.11.15`:
      `python -m pytest packages/plugin/tests/test_v28_09a_topologies.py packages/plugin/tests/test_v28_09b_topologies_wiring.py packages/plugin/tests/test_v28_10a_casting_workflows.py packages/plugin/tests/test_v28_14a_asi06_security.py packages/plugin/tests/test_v28_18a_ax_tools_v2.py packages/plugin/tests/test_v28_16a_steward_guild_rsi.py -q`
      -> `154 passed`.
- [x] Full suite at code head `16b1e49`, no `--deselect`, no `--basetemp`, Python `3.11.15`:
      `python -m pytest packages/plugin/tests -q` -> **`3 failed, 2080 passed, 18 skipped, 1 warning in 1185.08s`**.
      Two of the three failures
      `test_v25_ops_recovery.py::test_missing_yaml_override_is_typed_not_silent` and
      `test_v27_wave2c_domain_visual_oracles.py::test_visual_helper_reports_a_missing_asset_as_a_warning_not_a_failure`
      are pre-existing full-suite order interactions in files untouched by this wave train and reproduce
      on baseline `a2e9542` in the same order (baseline full suite: `3 failed, 1926 passed, 18 skipped in
      963.40s`, the two above plus `test_v25_policies_facade.py::test_role_profile_objects_round_trip_through_capability_code`,
      which 28.16's test reconciliation fixes); the third failure here is
      `test_v28_00_v27_residuals.py::test_doc_truth_gate_is_true_on_this_tree` on the stale `§2`
      inventory, which passes after the `verify_doc_truth.py --write` regeneration below.
- [x] Desktop: `node packages/desktop/build.mjs` -> `29` modules, `node --check OK`; `surface.test.mjs` ->
      `ALL CHECKS PASSED`; `wave4c.test.mjs` -> `ALL WAVE 4C CHECKS PASSED`; `browser_verify.mjs` ->
      `ALL BROWSER VERIFICATION CHECKS PASSED`.
- [x] Doc truth: `docs/ARCHITECTURE.md` §2 regenerated last with `python scripts/verify_doc_truth.py --write`;
      `scripts/verify_doc_truth.py` -> `doc truth: OK`, and the focused
      `test_v28_00_v27_residuals.py::test_doc_truth_gate_is_true_on_this_tree` passes.

### Release integration — 0.28.0

- [x] `wave/release-0.28.0` and `wave/28.23-live-lab2` were merged into `v28-master` with zero
      conflicts; `master` and existing tags were not touched.
- [x] Version carriers bumped to `0.28.0` in lockstep: `packages/plugin/plugin.yaml` (canonical),
      `packages/plugin/pyproject.toml`, `packages/plugin/skills/swarm/SKILL.md`,
      `packages/plugin/skills/swarm-cooperation/SKILL.md`,
      `packages/desktop/.hermes-package.json`, the rebuilt `packages/desktop/plugin.js`
      (`PLUGIN_VERSION_FALLBACK`, 32 modules) and the Python manifest fallbacks
      (`_policies/config.py`, `_bus/pool.py`, `_hooks/state.py`, `_board/room_auth.py`). The base
      `ee0167b` read `27.0.0` (`0.27.1` release `c528c1c` lives on `master`, not merged here).
- [x] Release docs updated: `CHANGELOG.md` `[0.28.0]` entry (Waves 28.0–28.23, SwarmBench `46/46`,
      live-lab PASS), `README.md`, `docs/ROADMAP.md`, `docs/SUPPORT-MATRIX.md`,
      `docs/ARCHITECTURE.md` (with the `§2` inventory regenerated), `docs/MARKETPLACE-CHECKLIST.md`,
      `docs/SWARMBENCH.md`, `docs/v28/README.md`, `docs/v28/LIVE-LAB-WORKFLOW.md` and this log.
- [x] `docs/v28/plugin-catalog-entry.yaml`: `version: "0.28.0"`, `sha` pinned in R2 to the real
      release commit R1 SHA `405e468cd3509f5258143f0c9029425f37a91de8` (no placeholder remains; the
      header comments describe the actual pin). No catalog PR has been opened.
- [x] Verification at release commit R1 (`405e468`): pushed CI run
      [`50055656162`](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/50055656162) — 8/8 jobs
      success (`2256` tests collected; Ubuntu 3.11/3.13/3.14 `2223 passed, 33 skipped`, macOS
      `2224 passed, 32 skipped`, Windows `2231 passed, 25 skipped`; desktop SSR `138` checks,
      browser `135`; `9 tool(s), 29 hook(s)`; install `--verify` `version=0.28.0, files=298`;
      `doc truth: OK`, `docs consistency: OK`). Annotated tag `v0.28.0` (object `0bd773b7…`) names
      R1 and GitHub Release `v0.28.0` is published non-draft; the post-tag R2 commit `c9e9470`
      carries the tagged SwarmBench receipt `swarmbench-v0.28.0-405e468.json` and the catalog SHA pin.
      R1 is five commits (`c4acfe0` explicit-only opt-in, `a354432` README/import baseline,
      `91fb7f3` narrow-header CSS, `3ecfa58` + `405e468` `§2` inventory). Remaining open: catalog
      admission (marketplace 34/36), three of four planned live labs, and the plan's sign-off
      checklist (unticked).

**Integration closure (named, not silent).** 28.18B and Wave 28.19 are marked `done` on the green
pushed CI run `49936261340` at `2b830a2`; the deferred core segments remain named above, and the pod
CLI/desktop surface wiring landed in `a473add` (merge of `c3a292b`).
