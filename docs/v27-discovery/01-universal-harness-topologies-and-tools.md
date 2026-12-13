# v27 discovery report 01 — universal harness, topologies, projects, models

**Scope:** Domains `TOOL`, `TOPO`, `PROJ`, `MOD` (40 of 120 questions).
**Frozen revision:** `dfa85db` — branch `v25.1-invisible-plumbing`, tag `v26.0.0`.
**Mode:** read-only. No file under `packages/`, `scripts/`, or the desktop source was modified; no git state changed.
**Method:** every answer cites `file:line` in `packages/plugin/` (or, where the coupling *is* the answer, the host file under
`hermes-agent/`), and every quantitative claim comes from a probe run against scratch data. Probes live outside the tree
(`%LOCALAPPDATA%\hermes\cache\scratch`, `%LOCALAPPDATA%\Temp\v27probe`) and are listed per answer.

**Runtime size at this SHA:** 143 non-test Python files, 163,801 LOC in `packages/plugin` (271 `.py` incl. tests).

## Scorecard roll-up (this report)

| classification | count | ids |
|---|---|---|
| `SOLID` | 9 | TOPO-04, TOPO-09, PROJ-01, PROJ-03, PROJ-04, MOD-01, MOD-03, MOD-07, MOD-08 |
| `FRICTION` | 11 | TOOL-02, TOOL-05, TOOL-10, TOPO-01, TOPO-06, TOPO-08, PROJ-02, PROJ-05, PROJ-07, MOD-02, MOD-05 |
| `HALF_WIRED` | 10 | TOOL-01, TOOL-04, TOOL-06, TOOL-08, TOPO-02, TOPO-03, TOPO-10, PROJ-06, PROJ-09, PROJ-10 |
| `SILENT_BUG` | 9 | TOOL-03, TOOL-07, TOOL-09, TOPO-05, PROJ-08, MOD-04, MOD-06, MOD-09, MOD-10 |
| `MISSING` | 1 | TOPO-07 |

Severity: **P1 = 3** (`TOOL-01`, `PROJ-08`, `MOD-10`), **P2 = 28**, **P3 = 9**. No P0: nothing here loses data
silently on a path a user reaches without a prior failure signal.

Four findings are worth the architect's attention before anything else:

1. `MOD-10` — `required_fields: ["verdict_data"]` is **unsatisfiable**: validation flattens the container into the
   merged dict (`_tools/submit.py:175-181`), so the field name it asks for can never exist. The refusal text at
   `_tools/submit.py:604` recommends exactly the names that fail.
2. `PROJ-08` — a `git add`/commit failure or 20 s git timeout at submit is swallowed by
   `except Exception: logger.warning` (`_tools/submit.py:1241-1242`) and the tool still returns `ok`, while the branch
   never lands. That is a false green.
3. `TOOL-01` — every teammate is built without the `skills` toolset and with **all** parent `mcp-*` toolsets
   disabled: `resolve_child_toolsets` intersects against a role profile whose `allowed_toolsets` never contains either
   (`_policies/capability.py:383-411`, `_policies/profiles.py:50`). "Works with every MCP server and skill" is not true
   at the child-build seam.
4. `TOOL-03` — the write-tool set is an exact 11-name literal (`_hooks/state.py:41-44`). An MCP filesystem write is
   gated for approval but is invisible to claim booking and to evidence invalidation
   (`_hooks/post_tool.py:503`, `:700-731`), so edits made through it never invalidate a green test.

---

# Domain 1 — Tool & harness universality (TOOL)

## TOOL-01 — Tool inheritance — `HALF_WIRED`, P1

**Finding:** A swarmed child inherits only `role_profile.allowed_toolsets ∩ parent`, so custom **skills** and every
parent **MCP** toolset are dropped by default; only hive tools are promoted back.

**Evidence**
- `_runner/spawn.py:495-502` — `parent_enabled = _parent_enabled_toolsets(...)`, then
  `toolsets = resolve_child_toolsets(profile, parent_enabled)`, then
  `disallowed_mcp = disallowed_parent_mcp_toolsets(...)`.
- `_policies/capability.py:383-411` — the child set is `profile.allowed_toolsets ∩ expand(parent)` plus the required
  `swarm-leaf`/`swarm-collab`; `delegate_task` is banned at `:392`.
- `_policies/profiles.py:50` — the base profile's `allowed_toolsets` is exactly
  `("swarm-leaf", "swarm-collab", "file", "terminal")`. No `skills`, no `mcp-*`.
- `_policies/capability.py:414-431` — every parent `mcp-`/`mcp__` toolset not named by the profile is returned as
  `disabled_toolsets`, and `_runner/hermes_bridge.py:576-597` attaches that list to the parent during child build.
- Skills are their own host toolset (`hermes-agent/tools/toolsets.py:120-124`: `skills = [skills_list, skill_view,
  skill_manage]`), so dropping the toolset removes `skill_view` from the child entirely.
- hive tools are re-added by direct schema promotion: `_runner/hermes_bridge.py:739-870`
  (`_promote_direct_hive_tools`), so the loss is asymmetric — swarm tools survive, host tools do not.

**Measured** (probe `probe_tool_01.py`, parent toolset list = terminal, file, skills, web, browser, vision,
mcp-github, mcp-filesystem, delegate_task, cronjob):
```
child_toolsets_coder      = ["file", "terminal", "swarm-leaf", "swarm-collab"]
skills_inherited          = false
disallowed_mcp            = ["mcp-github", "mcp-filesystem"]   (2/2 disabled)
explicit_toolsets=["skills"] -> "skills" kept (only path that works)
```
So 2 of 2 MCP servers and the only skill toolset are lost, and the loss is silent: nothing in the spawn result names
what was dropped (`_runner/spawn.py:940-980` returns `allowed_toolsets` only).

**Severity rationale (P1):** this is the single blocker for "works with every MCP server, skill, and browser": a
workflow that depends on an internal MCP server simply cannot run inside a swarm, with no diagnostic.

---

## TOOL-02 — Unknown / MCP tool gating — `FRICTION`, P2

**Finding:** Unknown tools default to *mutating* and are gated behind a parameter-bound approval rather than blocked,
which is safe — but the read-only escape hatch is a name-prefix heuristic that misses common read-only spellings, so
harmless lookups cost an approval round-trip.

**Evidence**
- `_policies/capability.py:722-771` — `classify_tool_posture`: known → `known`; `readOnlyHint=True` → `read_only`;
  name starts with `get_/list_/read_/search_` (or the segment after `__` does) → `read_only`; otherwise `mutating`.
- `_hooks/pre_tool.py:3079-3094` — posture attached per entry, `unknown_mutating` flag set.
- `_hooks/pre_tool.py:3111-3154` — `_unknown_tool_approval_gate`: a sha256-bound Tier-3 approval is required and
  consumed on retry; the message names the rule and the hash, and says how to fix it
  (`declare readOnlyHint=True`). This is good refusal design.
- Denial text: `_hooks/pre_tool.py:3097-3108`.

**Measured** (probe `probe_tool_01.py`, `classify_tool_posture`):

| tool | verdict |
|---|---|
| `mcp__github__get_issue` | read_only (`readonly-verb`) |
| `mcp__github__list_pulls` | read_only |
| `mcp__jira__jql_search` | **mutating** (tail `jql_search` is not `search_*`) |
| `cloudflare_search_docs` | **mutating** (no `__`; prefix is `cloudflare_`) |
| `connectors__gmail__send_email` | mutating (correct) |
| `mcp__filesystem__write_file` | mutating (correct) |

3 of 6 rows are read-only classifications and all 3 are correct; 2 of the 3 mutating rows are false over-blocks
(`mcp__jira__jql_search`, `cloudflare_search_docs`). The heuristic is `startswith` / last-segment `startswith` only — a
name like `*_search` or `*_get` never qualifies.

---

## TOOL-03 — Non-standard write tools — `SILENT_BUG`, P2

**Finding:** Claims, evidence invalidation, and per-turn file accounting key off an exact 11-name `WRITE_TOOLS` set, so a
file-mutating tool not in that set (MCP filesystem, a notebook/AST tool, a plugin-provided writer) mutates the tree
without invalidating prior green evidence.

**Evidence**
- `_hooks/state.py:41-44` — `WRITE_TOOLS = {write_file, edit_file, multi_edit, apply_patch, create_file,
  notebook_edit, str_replace, patch, move_file, copy_file, delete_file}` — a literal, not a policy.
- `_hooks/post_tool.py:503` — `e_write = e_name in _rs.WRITE_TOOLS`; `:662` builds `mut_or_term_entries` from
  `is_term | is_write | is_mut_term`; `_is_mutating_execute_code` covers `execute_code` only (`:506`).
- `_hooks/post_tool.py:700-731` — evidence invalidation runs only inside that filtered loop, so a tool outside the set
  cannot invalidate.
- `_guard/paths.py:475-498` — `_write_targets` reads path keys from args regardless of tool name, i.e. the information
  needed is available; only the gate is name-based. `_guard/storage_paths.py:366` additionally gates on
  `tool_name in WRITE_TOOLS`.
- Claims are booked from the same `is_write` flag: `_hooks/pre_tool.py:3451`.

**Measured** (probe `probe_tool_01.py`): of 7 plausible write names, 3 are recognised
(`notebook_edit`, `apply_patch`, `str_replace`) and 4 are not (`mcp__filesystem__write_file`, `mcp__jira__create_issue`,
`browser_exec`, `execute_code` — the last is covered only by the separate `is_mut_term` path).

Consequence: `evidence_invalidate` (`_hooks/post_tool.py:715-730`) is never called for an MCP write, so a green
`pytest` recorded before the MCP edit stays "valid" for the current tree only if the git tree sha also moved — and the
sha does move, so the failure is narrower than it looks: the *step's* claim set and the doc/scratch exemption logic
(`:702-713`) are bypassed, and a lane can write outside its claim without a claim conflict.

---

## TOOL-04 — Evidence beyond `terminal` — `HALF_WIRED`, P2

**Finding:** `evidence` rows are written from exactly one place — a non-spoofed `terminal` call — so a verification that
happens through `browser_exec`, `execute_code`, or an MCP test tool produces no evidence; the only other producer is the
submit-time auto-oracle, which re-runs a *command*.

**Evidence**
- `_hooks/post_tool.py:734-739` — `if em["is_term"] and not spoof and not _is_non_evidence_shell_cmd(...)` →
  `evidence_record(...)`. That is the only hook-side producer in the runtime tree.
- `_hooks/post_tool.py:909-917` — the pre-verify gate demands `_has_valid_current_evidence(...)` plus
  `gate_eval(...).evidence_ok`, bound to the current `git tree sha`.
- `_oracles/glue.py:281-314` — `run_evidence` runs `steps.evidence_cmd` → `work_packet.acceptance_cmd` → a built-in
  oracle (`_oracles/builtins.py` plan). This is the one path that creates evidence without the agent shelling out, and
  it is server-side inside `hive_submit`.
- `_hooks/post_tool.py:30-38` — `_NON_EVIDENCE_SHELL_VERBS` excludes `echo`, `pwd`, `ls`, `cat`, … so trivial shell
  commands cannot satisfy the gate (good), but no equivalent path exists for structured tools.

**Measured:** grep of runtime `evidence_record` call sites → 1 hook call site (`post_tool.py:739`), 1 definition
(`_bus/verification.py:286`), 1 artifact-writing oracle (`_oracles/glue.py:261`). 0 call sites for `browser_exec`,
`execute_code`, or MCP tools.

Consequence: a UI lane verified by screenshotting has no way to satisfy the gate except by shelling out to a command.
`_hooks/post_tool.py:948-951` then injects `"continue"` with "run verification checks after your latest edits", which is
the wrong instruction for that lane.

---

## TOOL-05 — Multimodal / vision flow — `FRICTION`, P3

**Finding:** Images cross `hive_artifact`/`hive_post` as a **path plus a hint string**, never as inline image content, so
a `@designer`/`@verifier` must spend an extra tool call (`vision_analyze`) to actually see the artifact.

**Evidence**
- `_tools/collab.py:569-570` — `if is_image: out["hint"] = "Image artifact — inspect visually using
  vision_analyze(image_path=path)."`; the payload carries `path`/`uri`/`mime` only (`:543-555`).
- `_tools/common.py:712-713` — `_attachment_inspect_hint` returns `"inspect with vision_analyze"` for
  image/screenshot/visual_diff kinds; attachments are stored, not embedded.
- `_tools/messaging.py:552-560` — inbox re-attaches the same hint on read.
- Vision is available as a toolset (`_policies/profiles.py:135` grants `vision` to designer/verifier-style profiles), so
  the capability exists; only the handoff shape is lossy.

**Measured:** 0 code paths put image bytes or a data URL into a packet/inbox payload; 2 hint strings and 1 tool name
(`vision_analyze`) are the entire multimodal bridge (`grep -n "base64|data_url|image_content"` in `_tools/` →
no match).

---

## TOOL-06 — Long-running background daemons — `HALF_WIRED`, P2

**Finding:** A dev server started in Turn 1 does survive to Turn 2 (teardown is scope-scoped, not turn-scoped), but
there is **no port allocation or lease**, and with more than one live lane the process-attribution seam gives up, so a
cancel can leave the server running — while parallel worktrees all default to the same port.

**Evidence**
- Teardown points: `_runner/cancel_steer.py:600-605` (cancel), `:713` (scope stop), `:956-963` (shutdown). Nothing calls
  `kill_lane_processes` at turn end — `_runner/child_turn.py:967-970` only *ends the lane lease*.
- Attribution seam: `_runner/proc_tree.py:671-694` patches `subprocess.Popen.__init__` process-wide;
  `_bound_lane()` at `:637-650` attributes a spawn only when the thread holds a lease **or exactly one lane is live**
  (`:647 if len(_ACTIVE_LANES) == 1`). With 8 parallel lanes, tool-executor threads are unattributable.
- Port handling: `grep -rn "\bport\b"` across `_tools/spawn.py`, `_runner/worktrees*.py`, `_bus/capacity.py` →
  no allocation, no lease, no collision check. The only `port` vocabulary in the plugin is the fact kind
  (`_bus/memory_artifacts.py:302`) and loopback URL parsing for Tier-3 approvals
  (`_hooks/db_queries.py:802-878`).

**Measured:** 0 port-allocation sites; 1 process-capture seam that degrades at ≥2 concurrent lanes
(`proc_tree.py:647`); teardown latency bound is the scope close, not the step.

---

## TOOL-07 — Subagent delegation collisions — `SILENT_BUG`, P2

**Finding:** `delegate_task` is correctly refused inside a swarm and inert when cold, but the process-attribution seam
installs a **process-wide** `subprocess.Popen` patch while any lane runs, so a concurrent cron job or another plugin's
spawn can be attributed to — and killed with — an unrelated swarm lane.

**Evidence**
- In-swarm refusal: `_policies/capability.py:392` bans `delegate_task` from child toolsets;
  `_hooks/pre_tool.py:3565-3585` blocks it with role-specific, actionable text (coordinator → "use `hive_spawn`";
  teammate → "post to `@coordinator`").
- Cold/no-swarm inertness: every hook short-circuits on `_is_swarm_or_opted_in` (`_hooks/pre_tool.py:126-133`) or on a
  missing scope binding, so an uninstalled/armed-off workspace behaves like plain Hermes.
- The collision: `_runner/proc_tree.py:671-694` replaces `subprocess.Popen.__init__` for the **whole process**, and
  `_note_spawn`/`_bound_lane` (`:637-668`) attribute a spawn from *any* thread to the single live lane. A cron-driven
  subprocess started during a one-lane swarm is then swept by `sweep_lane_processes`
  (`_runner/cancel_steer.py:963`, env-tag match at `proc_tree.py:854-870`).

**Measured:** 1 global monkeypatch (`Popen.__init__`), 0 opt-outs for non-swarm threads, attribution rule =
"thread lease **or** exactly one live lane" (`proc_tree.py:645-649`).

---

## TOOL-08 — Skill compatibility — `HALF_WIRED`, P2

**Finding:** Gate 7 protects only the two bundled swarm skills, so a user's own domain skill is never a tamper false
positive — but a worker does not receive the `skills` toolset at all by default, so it cannot load one either.

**Evidence**
- Protection set: `_hooks/state.py:62` — `_PROTECTED_SWARM_SKILLS = {"swarm", "swarm-cooperation"}`.
- Gate: `_hooks/pre_tool.py:3379` → `_is_swarm_skill_write_targets` / `_is_swarm_skill_shell_tamper`
  (`_guard/primary_gates.py:110-136`), which match only `…/skills/swarm/…` and `…/skills/swarm-cooperation/…`.
  A user skill such as `…/skills/company-deploy/SKILL.md` matches neither.
- Reachability: `skills_list`/`skill_view` live in the host `skills` toolset (`hermes-agent/tools/toolsets.py:120-124`);
  no role profile lists it (`_policies/profiles.py:50,97,116,…`), so `resolve_child_toolsets` drops it
  (probe: `skills_inherited=false`).
- Reads are not gated: `skill_view` is classified `known` (`_policies/capability.py:632`) and only *writes* to the two
  protected skills are blocked.

**Measured:** 2 protected skill names; 0 role profiles in `_policies/profiles.py` list `skills` in `allowed_toolsets`
(`grep -c '"skills"'` → 0); 1 escape hatch (`hive_spawn(toolsets=["skills", …])` reaches it — probe
`explicit_skills_kept=true`).

---

## TOOL-09 — Streaming & cancellation fidelity — `SILENT_BUG`, P2

**Finding:** Cancellation is cooperative plus an optional OS-process tree kill; a child blocked inside a synchronous C
extension or HTTP read in its own thread is not interrupted, and the pool worker stays occupied until the call returns.

**Evidence**
- `_runner/cancel_steer.py:562-609` — `_interrupt_live_runner`: set the `cancel_event`, call
  `agent.interrupt_control.request_hard_interrupt` and `agent.subagents.registry.interrupt_subagent` (both
  `contextlib.suppress`ed), then — only when `kill_tree=True` — `_proc_tree.kill_lane_processes` on the lane's **OS**
  processes (`:599-605`).
- `_runner/cancel_steer.py:612-635` — `cancel_active_runner` drops a queued wake or signals the active record; it never
  joins or reaps the worker thread.
- Pool: `_runner/cancel_steer.py:78-93` — worker count is `min(512, max(32, cap+16, queued+16))`, and an in-flight
  thread is counted against it until it returns.
- The only time bound on a lane is a lease, `_runner/proc_tree.py:598` (`MAX_LANE_LEASE_S = 6*3600`), not a thread
  reaper.

**Measured:** 3 cooperative signals, 0 thread-interruption primitives (no `PyThreadState_SetAsyncExc`, no
`Thread._stop`), 512 = hard worker ceiling. A 10-minute C-extension call therefore holds 1/512 of the pool for 10
minutes after cancel.

---

## TOOL-10 — Host-agnostic seam — `FRICTION`, P2

**Finding:** The engine is *nearly* portable: 14 static host imports in 10 files plus 16 dynamically-resolved host module
paths, concentrated in three files; an adapter layer of roughly the size of `hermes_bridge.py` would cover it.

**Evidence — static imports (14 sites, 10 files)**
| site | what it needs |
|---|---|
| `_runner/hermes_bridge.py:80` | `agent.daemon_pool.DaemonThreadPoolExecutor` |
| `_runner/stream_callbacks.py:79` | `agent.display.get_tool_emoji` |
| `_runner/hermes_bridge.py:189-201` | 11-entry host-internals probe table (the real contract, with `required` flags) |
| `_hooks/db_queries.py:658` | `agent.subagents.registry` |
| `_hooks/lifecycle.py:566,591,592` | `tools.calls.suppress_post_tool_call_hook`, `agent.subagents.sessions.stored_child_session`, `persistence_assembly.open_persistence/profile_scope` |
| `_hooks/opt_in.py:301,302,364` | `persistence_assembly`, `agent.title_generator`, `agent.memory_provider` |
| `_hooks/pre_llm.py:967` | `agent.delegation_provider` |
| `_hooks/telemetry_store.py:266` | `agent.usage_pricing` |
| `_hub/core.py:148` | `hermes_cli.plugin_events` |
| `_policies/capability.py:360` | `agent.subagents.toolsets._expand_parent_toolsets` |
| `_guard/paths.py:398` | `tools.env_var_tools.get_current_working_directory` |
| `__init__.py:44` | `import tools` (bare-package fallback) |

**Evidence — dynamic host paths (16 distinct, all via `_lazy_hermes_attr`/`_resolve_dynamic_attr`)**
`agent.subagents.results` (7 uses), `agent.subagents.registry` (8), `persistence_assembly` (6), `persistence` (4),
`hermes_cli.plugin_events` (3), `agent.subagent_lifecycle` (3), `tools.registry` (2), `tools.calls` (2), `run_agent` (2),
`persistence.conversation.messages` (2), `hermes_cli.observability.relay_shared_metrics` (2), `agent.subagents.spawn` (2),
`agent.subagents.sessions` (2), `agent.subagents.config` (2), `agent.interrupt_control` (1), `agent.subagents.toolsets` (1).

**Measured:** 143 runtime `.py` files; 14 import sites / 10 files; 16 dynamic module paths; 1 canary that degrades to
public delegation when a required hook disappears (`_runner/hermes_bridge.py:204-256`,
`_runner/child_turn.py:720-738`). Adapter effort estimate: the surface a portable engine must supply is
(1) child-build + child-turn, (2) session persistence/resume, (3) tool-registry introspection, (4) a process pool,
(5) an event bus — i.e. ≈ 5 interfaces, ~400–600 LOC, against 921 LOC of `hermes_bridge.py` and 991 of `child_turn.py`
that mostly do argument shaping and state.

---

# Domain 2 — Topology universality & loop physics (TOPO)

## TOPO-01 — Cyclic evaluator-optimizer loop — `FRICTION`, P2

**Finding:** The `edges_json` router is real, deterministic, and correctly bounded (`max_loops`), but each iteration's
work packet contains only the edge's `brief` string — the prior diff and the verifier's structured critique are not
carried into the retried step.

**Evidence**
- `_bus/steps_dag.py:578-664` — `evaluate_step_edges`: condition match (`:556-576`), per-edge counter in
  `work_packet.edge_loops` (`:611-634`), `used >= max_loops` → `escalate_coordinator` (`:621-632`), actions
  `warm_reassign | trigger_step | escalate_coordinator` (`:639-651`).
- `_runner/outer_loop.py:543-590` — on completion/failure the router runs and a `warm_reassign` creates the next step via
  `step_reassign_warm(...)` with `brief_txt` (`:557`) and wakes the same lane (`:571-582`).
- `_bus/steps.py:342-345` — the new step's packet is `{"objective": brief, "reassigned_from_wave": n}` (+ edge_loops at
  `:346-347`). No `failed_checks`, no `falsifier`, no diff, and `attempt` resets to 1 (`:334`).
- Convergence guard against duplicate steps: `_bus/steps.py:300-312` refuses a reassign while the lane has an open step.

**Measured** (probe `probe_topo.py`, `max_loops=4`, six evaluations):
```
[("warm_reassign",1,4) ("warm_reassign",2,4) ("warm_reassign",3,4) ("warm_reassign",4,4)
 ("escalate_coordinator",4,4) ("escalate_coordinator",4,4)]
edge_loops persisted = {"0": 4}
```
The loop physics are exact (4 then escalate, idempotent afterwards); the payload is the gap.

---

## TOPO-02 — Best-of-N competitive `race_group` — `HALF_WIRED`, P2

**Finding:** Racers do get isolated worktrees by default and losers are retired, but there is no blinded comparison
mechanism — `adopt_winner` is a manual coordinator call — and losing branches are *deliberately* never deleted.

**Evidence**
- Isolation: `_tools/spawn.py:1034-1048` — `iso_mode` defaults to `auto` (`_policies/config.py:59`) and
  `provision_worker_worktree` is called per lane; a branch per lane is `swarm/<scope>/<lane>`
  (`_runner/worktrees_git.py:428-430`).
- `race_group` is stored and indexed (`store_schema.py:84,513`) and surfaced as `race_groups` in `/state`
  (`_board/graph_timeline.py:37`), i.e. a UI grouping.
- `adopt_winner`: `_tools/tasks.py:881-932` — owner/coordinator only, marks the winner `done`, marks every other racer
  `skipped`, and `wake_member(..., "retire")` per loser (`:913-924`). No judge, no comparison artifact, no score input.
- Branch retention is explicit: `_runner/worktrees_git.py:978-981` — "Branches are kept on purpose". Worktree dirs are
  removed only by `cleanup_scope_worktrees` at close (`_runner/worktrees.py:50-104`, called from
  `_tools/scope_lifecycle.py:568,895`).

**Measured:** 3 racers → 3 worktrees + 3 branches; 0 branches removed by `adopt_winner`; 1 manual call to pick the
winner; 0 blinded-comparison helpers (`grep -n "blinded|compare"` in `_tools/tasks.py` → no race comparison path;
blinding only exists for reviews, `_bus/reviews.py:21-106`, and for packets `_runner/work_packet.py:532-534`).

---

## TOPO-03 — Map-reduce fan-out at 30+ shards — `HALF_WIRED`, P2

**Finding:** The fan-in is prompt-cheap (one wake, no inbox flood) but carries **nothing**: the downstream step's packet
does not mention the 30 upstream steps, and the dependency IDs never appear.

**Evidence**
- Fan-in triggering: `_runner/outer_loop.py:840-886` — on each completion the pending set is re-checked; when
  `_deps_satisfied_compat` passes it emits **one** wake
  `"Prerequisites completed; @synth is now ready to start."` (`:877-886`). With `auto_spawn_on_ready` it spawns instead
  (`:860-864`).
- `{"all": [1..30]}` is normalised and satisfied by `_bus/steps.py:209-231` (`_deps_satisfied`).
- Packet content: `_runner/work_packet.py:562-594` compiles goal/constraints/acceptance/objective; there is no
  dependency-summary section (nothing reads `depends_on_json` into the packet).

**Measured** (probe `probe_topo.py` — one scope, 30 completed shard steps each with a 40-line delta artifact, then a
`synthesizer` depending on `{"all": [1..30]}`):

| metric | value |
|---|---|
| synthesizer packet | **1,007 chars ≈ 288 tokens** |
| upstream step ids present in packet | **0 / 30** |
| upstream summaries present | **0** |
| messages addressed to `@synth` | **0** |
| messages in scope | 30 (one per shard submit) |
| artifacts in scope | 60 (delta + evidence per shard) |

So the answer to "what prompt size and inbox flood hits the downstream step" is: 288 tokens and zero messages — the
flood risk is absent, and so is the fan-in substance. A 30-way map is safe to run; the reduce step has to rediscover
everything from the board.

---

## TOPO-04 — Reactive fact subscriptions — `SOLID`, P3

**Finding:** `subscribe_facts_json` is fully wired: a `hive_memory(put)` matches subscriptions and wakes (or spawns) the
subscribed steps.

**Evidence**
- Write: `_bus/steps.py:56-82` (`subscribe_facts` → `subscribe_facts_json`), and via the tool at
  `_tools/tasks.py:602-619`.
- Match: `_bus/memory_artifacts.py:614-644` — `matching_fact_subscribers`, supports exact, `*`, and `prefix*`; selects
  `pending/waiting/blocked` steps or a dormant roster row.
- Trigger: `_tools/collab.py:210` — after a successful fact put, `_t._driver.wake_fact_subscribers(ctx, conn, scope_id,
  res["key"], res["value"])`.
- Wake: `_runner/outer_loop.py:424-473` — wakes a warm session or `spawn_step` for a cold one, message
  `"Subscribed fact updated: <key> = <value>"` (`:459`).

**Measured:** 1 producer, 1 matcher, 1 waker, 0 unwired columns (`grep subscribe_facts` → 8 runtime hits, all on the
path). Scope-local only (`WHERE s.scope_id=?`, `:622`) — correct given scope isolation.

---

## TOPO-05 — Multi-reviewer quorum & debate — `SILENT_BUG`, P2

**Finding:** Quorum convergence is implemented and conservative by default (one `request_changes` against a 2-approval
quorum escalates), but `scope_close` only ever *uses* a **converged** review — an open or escalated review with a FAIL
vote does not block a close that has exit-0 evidence.

**Evidence**
- Vote + convergence: `_bus/reviews.py:284-357`. `need_app = quorum.approve|k|len(reviewers)` (`:340`),
  `expected_n = max(need_app, quorum.of|len)` (`:341`); `approvals >= need_app → converged` (`:346-347`);
  `changes > (expected_n - need_app) or len(votes) >= expected_n → escalated|changes_requested` (`:348-349`).
- Author/self-vote protection: `:315-319`; only listed reviewers may vote.
- Close gate: `_bus/verification.py:851-858` — per scope, `review_ok = has_converged_review`, passed into
  `step_qa_gate(..., scope_review_ok=…)`; `step_qa_gate` at `:811` sets `verdict_ok = bool(scope_review_ok)` and then
  `ok = (evidence_ok or verdict_ok) and (verdict_ok or not requires_verdict)` (`:828`).
- There is **no** read of `reviews.state in ('open','changes_requested','escalated')` anywhere in the close path
  (`grep "open_reviews|blocking_reviews"` → none).

**Measured (by construction):** with `{approve:1, of:2}` one PASS reaches `converged` while a second reviewer's FAIL is
ignored (`reviews.py:346`); with the default `{approve:2, of:2}` a FAIL escalates — and the escalated state is not read
at close. Two failure modes, one of which (`approve=1`) is a genuine sycophancy hole.

---

## TOPO-06 — Fractal tier-C child scopes — `FRICTION`, P2

**Finding:** Each scope level integrates its own lanes onto its own `project_root` (via a per-scope
`swarm/<scope>/integrate` branch) in the order *descendants first, then self*; there is no parent integrate branch, and
parent lanes are not rebased onto a child's landed commits.

**Evidence**
- Per-scope integrate branch: `_runner/worktrees_git.py:665` — `int_branch = f"swarm/{sc_slug}/integrate"`;
  submit enqueues and merges the lane there (`:644-733`).
- Close order: `_tools/scope_lifecycle.py:808-829` — `for target_sid in [*descendants, scope_id]:
  integrate_scope_worktrees(conn, target_sid, project_root=_scope_project_root(conn, target_sid))`; a failure rolls the
  whole close back (`:830-855`).
- Rollup on child close: `_tools/scope_lifecycle.py:969-1003` — `scope_rollup_to_parent`, wakes the parent
  coordinator (never Primary for a nested scope, `:992`), spawns `auto_spawn_on_ready` steps (`:979-983`).
- Integration truth: `_runner/worktrees_handback.py:512-560` — "Truth comes from git, not from queue state"; conflicts
  are reported as `conflict_files` and block the close.

**Measured:** 2 integration passes per 2-level tree; 0 rebase calls from `integrate_scope_worktrees` on other lanes'
worktrees (`grep "rebase"` in `_runner/worktrees_handback.py` → only the queue helper's own rebase at
`_runner/worktrees_git.py:644`). A parent lane whose base predates a child's landed commits keeps that stale base — its
merge is valid but tests it ran were run against the pre-child tree.

---

## TOPO-07 — Dynamic mid-flight graph surgery — `MISSING`, P2

**Finding:** There is no per-step pause/resume primitive: `step_reparent` rewires dependencies (cycle-checked) but does
not park a running worker, and `/swarm suspend` is scope-wide, RAM-only, and not consulted by the runner.

**Evidence**
- Available verbs: `_tools/tasks.py:1207` — `dag, claim, split, plan_steps, lease, checkpoint, adopt_winner, cancel,
  reparent, skip, requeue`. No `pause`.
- `step_reparent` (`_bus/steps_dag.py:385-447`) rewrites `depends_on_json`, `child_session`, `lane_key`; it never
  touches `status`, the roster, or the runner registry.
- Scope suspend: `_hooks/session_maps.py:400-408` stores the flag in `_SUSPENDED_SCOPES` (an in-memory dict,
  `_hooks/state.py:239`); consumers are `pre_llm` and `pre_tool` only (`pre_tool.py:3536` blocks mutations). No
  `_runner/` module reads it (`grep _SUSPENDED_SCOPES` → 3 hook modules, 0 runner modules).
- A suspended scope resumes after a gateway restart because the flag is not persisted (`state.py:239` is a plain dict,
  cleared at `_hooks/db_queries.py:982`); only `scopes.state == 'suspended'` would persist, and
  `set_scope_suspended` does not write it.

**Measured:** 0 pause/step-park primitives; 2 suspend consumers, both hook-side; 1 RAM-only flag.

---

## TOPO-08 — Zero-overhead solo loop (`P3` vs single agent) — `FRICTION`, P2

**Finding:** A `P3` run on a 20-line fix costs 5 orchestration tool calls and ~3 extra prompt bootstraps (~864 tokens of
packet + 5,208 tokens of schemas) before any work happens; the solo path is 1–2 calls.

**Evidence**
- `_bus/profiles.py:320-341` — `P3` = `primary + builder + verifier`, `topology="flat"`, `mail=direct` with
  `peer_dm=True`, `verification=mode "single"`, `worktrees="optional"`, `campaigns="off"`, "No coordinator, no lead".
- The minimum ceremony: `hive_scope(open)` → `hive_spawn(builder)` → `hive_spawn(verifier)` → builder `hive_submit` →
  verifier `hive_submit(PASS)` → `hive_scope(close)` = **6 tool calls, 3 LLM turns** (builder, verifier, Primary close),
  vs a single-agent edit+test turn.
- Per-turn prompt bootstrap: `compile_work_packet` (`_runner/work_packet.py:562`), plus the 9 hive schemas
  (`packages/plugin/schemas.py`, `ALL_SCHEMAS`).

**Measured:** 3 packets × 288 tokens = **864 tokens** of bootstrap for a 3-seat P3 (probe `probe_topo.py` packet
measurement reused); `ALL_SCHEMAS` = 18,229 chars ≈ **5,208 tokens** promoted onto every child
(`_runner/hermes_bridge.py:631-638, 851-859`); 6 orchestration calls, 3 of them pure tax (`scope(open)`, 2×`spawn`).

---

## TOPO-09 — Peer-to-peer direct collaboration — `SOLID`, P3

**Finding:** Peer DMs route directly (no coordinator hop) and the ping-pong breaker resets whenever the scope's progress
fingerprint changes, so productive negotiation is not cut off at the bounce cap.

**Evidence**
- `_runner/child_turn.py:487-522` — `pair_cap = _max_pair_bounces_cap(ctx)` (default 6, `_policies/config.py:48`);
  window 1,800 s (`:495`); `progress_fp = _scope_progress_fingerprint(conn, scope_id)` and
  `if progress_fp != prev_fp: timestamps = []` (`:505-508`) — progress clears the counter.
- Trip is a refusal with a count: `"peer ping-pong breaker tripped (n/6 bounces)"` (`:511`).
- Routing: `@name` posts wake the addressee directly (`_tools/messaging.py` `to=` path; profile mail `peer_dm=True` for
  P3 at `_bus/profiles.py:327-331`).

**Measured:** cap 6 per pair per 30 min, reset on any progress-fingerprint change; 0 coordinator hops for a direct
`@backend` mention.

---

## TOPO-10 — Custom user topologies — `HALF_WIRED`, P2

**Finding:** The declarative vocabulary exists (`plan_steps` accepts per-step deps, `edges`, `subscribe_facts`,
`race_group`, `acceptance_cmd` with no Python), but there is no **saved** topology/template object — a workflow can be
described once, never named and re-instantiated.

**Evidence**
- `_tools/tasks.py:602-619` — per-subtask `subscribe_facts` and `edges` are accepted and written to the row.
- `_tools/tasks.py:934-1000` — `plan_steps` accepts `steps[]` with `name/objective/role/paths/read_only/workstream/
  acceptance_cmd/contract_schema/required_fields`, plus `depends_on_indices` for intra-batch DAG.
- Schema: `packages/plugin/schemas.py:262-263` (`subscribe_facts`, `race_group` on `hive_task`).
- Store: `store_schema.py:85-86,308-309` (`edges_json`, `subscribe_facts_json`).
- No template registry: `grep -rn "workflow_template|topology_template"` → 0 runtime hits; the only "template" strings in
  `_tools/` are unrelated (`_tools/confinement_roots.py`, `_tools/scope_lifecycle.py`).

**Measured:** 5 declarative topology fields persisted; 0 reusable template rows/tables; a TDD 4-step graph must be
re-typed on every scope.

---

# Domain 3 — Project & domain agnosticism (PROJ)

## PROJ-01 — No-git plain directory — `SOLID`, P3

**Finding:** A folder with no `.git` degrades cleanly: worktree isolation falls back to `shared_claims` in ~20 ms, and a
separated shadow repository (created by the watchdog) restores diff, tree-sha evidence, and undo without writing into
the user's folder.

**Evidence**
- `_runner/worktrees_git.py:414-425` — missing dir → `fallback: shared_claims`; not a repo → `fallback:
  shared_claims, reason "not a git repository"`.
- Shadow repo: `_runner/shadow_git.py:1-21` (separate `--git-dir` outside the project), created for open scopes by
  `_watchdog/service.py:235-318` (`ensure_shadow_repos`, ≤8 scopes per pass).
- Probe path: `_hooks/pre_tool.py:1879-1886` — a failed `rev-parse HEAD` falls through to `_shadow_git_probe`, so diff
  previews and undo work without a `.git`.

**Measured** (`probe_proj_git.py`, scratch dir with one `notes.md`):
```
provision → {ok:false, fallback:"shared_claims", reason:"not a git repository"} in 21.5 ms
```
No exception, no crash, no gate disabled other than per-lane worktrees.

---

## PROJ-02 — Empty brand-new repo (unborn `HEAD`) — `FRICTION`, P2

**Finding:** `provision_worker_worktree` refuses an unborn `HEAD` cleanly ("no valid base commit"), but because the
folder *is* a git repository no shadow repo is created, so the scope runs with no tree-sha and the pre-tool integrity
probe returns `ok:false` for every call.

**Evidence**
- `_runner/worktrees_git.py:423-425` — `rev-parse <base|HEAD>` failure → `{"ok": False, "fallback": "shared_claims",
  "reason": "no valid base commit (empty repo)"}`.
- `_hooks/pre_tool.py:1878-1886` — probe: `rev-parse HEAD` fails → try shadow → else
  `{"ok": False, "error": "rev-parse HEAD failed"}`.
- `_hooks/pre_tool.py:1935-1939` — when the probe is not OK the integrity watch is popped and the call proceeds
  ungarded: `_watch_project_root` becomes a no-op for the whole scope.
- Shadow creation is conditioned on a *non-git* root (`_runner/shadow_git.py:1-16`), so an unborn repo is not covered.

**Measured** (`probe_proj_git.py`): `git init` only, then provision → `{ok:false, fallback:"shared_claims",
reason:"no valid base commit (empty repo)"}` in 42.9 ms; stderr `fatal: ambiguous argument 'HEAD'`.
Classification: graceful (no crash) but degraded and silent — the run continues with claims-only isolation and no
evidence binding.

---

## PROJ-03 — 100,000-file monorepo scaling — `SOLID`, P3

**Finding:** Both hot paths are bounded: the packet's workspace indexer stops at 12 entries / depth 2 (**5.4 ms,
81.6 KB peak** on 50k files), and the pre-tool digest probe is a `git status` of the dirty set (**~60 ms**).

**Evidence**
- `_runner/work_packet.py:522-559` — `_compact_workspace_tree`: `max_depth=2`, `limit=12`, early `return` when
  `len(entries) >= limit` (`:555`), skips `.git/node_modules/.venv/dist/...` (`:459-470`).
- `_hooks/pre_tool.py:1861-1917` — `_project_root_probe`: `rev-parse HEAD` + `status --porcelain=v1 -z`, then one
  `stat()` **per changed path** (`:1906-1910`), digest of `{head, sorted(entries)}`.
- Note: roots under `$HERMES_HOME` are excluded from the indexer (`:514`) — measured directly (my first probe inside the
  Hermes cache returned 0 entries).

**Measured** (`probe_proj_03.py` + `_03b.py`, synthetic tree = 500 dirs × 100 files = **50,028 files**):

| path | result |
|---|---|
| indexer, 50k files | **5.4 ms**, 81.6 KB peak, 12 entries |
| indexer, worst case (files only at depth 3) | 6.5 ms, 12 entries |
| `_project_root_probe`, clean tree | **62.6 ms** (git `rev-parse` 19.5 ms + `status` 38.5 ms) |
| `_project_root_probe`, 12 dirty files | 57.4 ms, 12 tracked paths |

Token cost: the index contributes ≤12 path strings (≈60 tokens). RAM: <0.1 MB. The probe is paid **per mutating tool
call**, not per poll — ~60 ms on a 50k-file index is acceptable but is the dominant per-call hook cost in a monorepo.

---

## PROJ-04 — Unicode, spaces & RTL paths — `SOLID`, P3

**Finding:** Arabic + spaces + parentheses go through worktree provisioning, shell-lexing, and claim normalization
without mangling.

**Evidence**
- `_runner/worktrees_git.py:428-431` — only the *scope/lane slugs* are sanitised (`_safe_wt_slug`, `:25`); the worktree
  path derives from the bus root, not the project path, so a non-ASCII project path never becomes a git argument beyond
  `-C prog`.
- `_guard/shell_lex.py:1192-1216` — `_extract_shell_cd` returns the resolved directory from a quoted `cd`.
- `_bus/claims.py:828-869` — `claim_normalize_path` folds to a project-root-relative item; `_claim_items_overlap`
  (`:555`) does glob-aware overlap.

**Measured** (`probe_proj_git.py`, root `…\مشروع جديد\src (v2)`):
```
provision  → {ok:true, mode:"worktree", branch:"swarm/sc_unicode/coder"} in 155.1 ms
worktree exists, file.py present
_is_mutating_terminal_text('cd "<rtl path>" && python -c ... && rm file.py') → True
_extract_shell_cd(...) → 'C:\\...\\مشروع جديد\\src (v2)'
claim_normalize_path(<root>/file.py) → 'file.py'
_claim_items_overlap('file.py','*.py') → True
```

---

## PROJ-05 — Pure knowledge / non-code tasks — `FRICTION`, P2

**Finding:** The packet is software-shaped for every domain: it advertises "Available checks (200 ms preflight): python
-m pytest -q" in a research folder, and the evidence gate accepts only exit-0 commands or a built-in code oracle.

**Evidence**
- `_runner/work_packet.py:562-594` + the rendered "Available checks" line (preflight oracle discovery) appear
  unconditionally — measured in the packet body of a *migration* scope (see quote below).
- Oracles: `_oracles/glue.py:139-184` — `step_plan` order is `steps.evidence_cmd` → `acceptance_cmd` → built-in
  `build_plan(files, work_root)`; `_oracles/builtins.py` selects by touched file extension.
- Gate: `_hooks/post_tool.py:902-931` — `needs_ev` is true when `profile.requires_evidence_by_default` or a step
  acceptance command exists; evidence rows come from shell commands only (TOOL-04).
- Domain packs exist to soften this (`domain_packs.py`, PROJ-06) but the packet does not use their oracles.

**Measured** (probe `probe_topo.py`, non-Python goal "migrate 30 modules", scratch scope):
```
"…Available checks (200 ms preflight):\n- python -m pytest -q\n\nTool hygiene: … stop background processes
with process_manage(action='kill')."
```
A `researcher → analyst → writer → editor` swarm gets the same paragraph, and its only proof option is a shell command.

---

## PROJ-06 — `DomainPack` reality check — `HALF_WIRED`, P2

**Finding:** The 11 packs change workstream taxonomy/labels (and playbook selection) but their
`verification_oracles` blocks are **dead data** — 11 definitions, 0 readers.

**Evidence**
- 11 packs, each with a `verification_oracles` dict: `domain_packs.py:22,37,52,67,82,97,112,127,142,157,172`.
- `verification_oracles` appears in exactly one other place — copied into the pack object at `domain_packs.py:243`.
  `grep -rn "verification_oracles"` over `packages/plugin` → 12 hits, all inside `domain_packs.py`.
- What *is* consumed: workstream taxonomy/labels (`_board/workstreams.py:145-160`, `graph_timeline.py:37-64`,
  `projection.py:427`), and the pack id selects playbook rules (`_runner/work_packet.py:832-836`).
- Scope selection: `_tools/scope.py:195-254` (explicit `domain_pack` or `auto_detect_domain_pack`, persisted on the
  scope).

**Measured:** 11 packs × 1 dead `verification_oracles` block = 11 dead config blocks; 2 live effects (label taxonomy,
playbook selection); 0 oracles reachable from `_runner/` or `_oracles/`.

---

## PROJ-07 — Dirty working tree at launch — `FRICTION`, P2

**Finding:** A pre-dirty repo is handled conservatively — lanes branch from committed `HEAD`, and a close that would
overlap the user's uncommitted bytes refuses to merge and raises `needs_you` — but the coder never sees those
uncommitted edits, so the work may be built on a stale view of the files.

**Evidence**
- Base point: `_runner/worktrees_git.py:423-426` — `resolved_base = rev-parse HEAD` (committed tree only; no stash, no
  `--work-tree` copy).
- Close-time overlap: `_runner/worktrees_handback.py:452-469` — `_project_dirty_paths` parses
  `status --porcelain=v1 -z -uall`; `:472-509` — `_post_human_overlap_escalation` posts a pinned `need_decision`
  *without* merging, staging or rewriting (`:489-493`).
- Failure is explicit at close: `_tools/scope_lifecycle.py:830-855` rolls back and returns `conflict_files`.

**Measured:** 1 base point (committed `HEAD`); 0 reads of the dirty set at *provision* time (grep `dirty` in
`_runner/worktrees_git.py` → only `_project_dirty_paths` in the handback module); escalation deduped per
`(scope, branch)` (`:488,495-501`).

---

## PROJ-08 — Binary assets, large files, `.ipynb` — `SILENT_BUG`, P1

**Finding:** Nothing distinguishes binary/large/notebook content at submit: everything unignored is `git add`ed inside a
20 s timeout, and — worse — any commit failure or git timeout is swallowed by the caller and the submit still reports
success.

**Evidence**
- `_runner/worktrees_git.py:540-638` — `_stage_and_commit_worktree`: `status` (`:543`), selective `_add_path` (`:554-600`),
  `git add --pathspec-from-file=-` (`:606-611`), `diff --cached --quiet` (`:616`), `git commit` (`:624`).
  Only `commit` catches `subprocess.TimeoutExpired` (`:625-626`); `status`/`add`/`diff` inherit `_run_git`'s
  `timeout=20` (`:116-136`) and raise.
- No size/type filter: `_handback_skip_rel` (`:85-96`) skips dependency dirs, secrets and NTFS-junk names — not
  `.png/.db/.ipynb`, not bytes.
- The swallow: `_tools/submit.py:1227-1242`
  ```python
  try:
      merge_q_res = _t._driver.enqueue_and_rebase_worktree(...)
  except Exception as mq_exc:
      _t.logger.warning("enqueue_and_rebase_worktree failed: %s", mq_exc)
  ```
  then falls through to `return _t._ok(...)` (`:1263`). A `commit_failed`/`repo_lock_stale` return value is likewise
  ignored.
- Repo hooks are honoured (never `--no-verify`, `:621-624`), so a pre-commit hook that rejects a 100 MB blob fails the
  commit — and that failure is the one just swallowed.

**Measured:** 0 size/BLOB guards; 1 uncaught 20 s timeout class (`git add`, `git status`) vs 1 caught (`commit`);
1 swallowed caller (`submit.py:1241`). Consequence: a lane whose 100 MB dataset or notebook never committed still
reports `status=done`, and the close-time integration sees no branch commits — a verified close with the work absent.

---

## PROJ-09 — Submodules, nested git repos & workspaces — `HALF_WIRED`, P2

**Finding:** A non-git umbrella containing nested repos gets claims-only isolation (no worktrees) and a working shadow
repository, but each nested repo's own history/claims are invisible to the swarm.

**Evidence**
- `_runner/worktrees_git.py:417-421` — `rev-parse --is-inside-work-tree` at the umbrella → false → `shared_claims`.
- Submodules (a real one) *are* handled: `_runner/worktrees_git.py:871-914` (`_submodule_paths`,
  `_ensure_submodules`, `git submodule update --init --recursive`), and a failed init refuses the lane (`:475-484`).
  Nested independent repos are not that shape.
- Shadow over the umbrella: `_runner/shadow_git.py:218` (`ensure_shadow_repo`), `_watchdog/service.py:235-318`.
- Claims: `_bus/claims.py:828-869` normalises relative to the scope's `project_root`, so a claim on
  `frontend/src/x.py` and one on `backend/src/x.py` are distinct — but neither repo's branch state is consulted.

**Measured** (`probe_proj_nested.py`, umbrella with `frontend/.git` + `backend/.git` + `README.md`):
```
provision → {ok:false, fallback:"shared_claims", reason:"not a git repository"}
ensure_shadow_repo → ok in 670.1 ms (created:true, head present)
_project_root_probe(umbrella) → ok:false  (probe ran without the scope's bus root in $HERMES_SWARM_DB_PATH)
```
The probe failure is an artefact of the probe harness (production derives the bus root from the live DB path,
`_hooks/pre_tool.py:85-100`); the substantive finding is the shared-claims fallback with no per-repo integration.

---

## PROJ-10 — Environment hydration across ecosystems — `HALF_WIRED`, P2

**Finding:** Hydration is hardcoded to `node_modules` and `.venv`, plus an opt-in `.worktreeinclude`; Rust, Go, Java,
PHP, Ruby, and `.env*` files are not covered, and the include file deliberately refuses anything secret-looking.

**Evidence**
- `_runner/worktrees_git.py:486-499` — the entire hydration loop: `for dep_name in ("node_modules", ".venv")`, junction
  on NTFS / symlink on POSIX, only when the target is absent and not itself a reparse point.
- `_runner/worktrees_git.py:500-513` — `.worktreeinclude`: one relative path per line, `..` refused, files copied only,
  and `_SECRET_INCLUDE_RE.search(rel)` skips anything secret-shaped (`:507`).
- Secret filter also applies at stage time: `_handback_skip_rel` → `_SECRET_INCLUDE_RE` (`:85-96`).

**Measured:** 2 auto-hydrated ecosystems (Node, Python-venv); 0 for `target/`, `vendor/`, `.gradle/`, `~/.cargo`,
`~/.m2`, `Gemfile.lock` bundles; `.env.local` reachable only by hand-listing it in `.worktreeinclude` — and it is
matched by the secret filter, so listing it is a no-op (`_SECRET_INCLUDE_RE` covers `.env*`).
A Rust/Go/PHP lane in a fresh worktree therefore starts with no dependencies and no environment file.

---

# Domain 5 — Model diversity & multi-provider resilience (MOD)

## MOD-01 — Heterogeneous role-to-model routing — `SOLID`, P2

**Finding:** Per-role model/provider/effort routing is real and per-child: tiers resolve from config, explicit
`model`/`provider` overrides win, and the spec is passed into the child build.

**Evidence**
- `_runner/spawn.py:440-493` — `tier_name = overrides.model_tier | packet.model_tier | profile.default_model_tier`;
  `tier_spec = _resolve_model_tier_spec(ctx, tier_name)`; `model`/`provider` overridden by args (`:444-447`);
  `reasoning_effort` (`:345-369` in `hermes_bridge`) and `service_tier` (`:493`).
- `_runner/hermes_bridge.py:125-170` — tier resolution from `ctx.get_config("swarm_model_tiers")`, then
  `model_tier_<name>`, then the package's `get_runtime_config()`; accepts `"provider/model"` strings and dicts.
- Transport: `_runner/hermes_bridge.py:873-921` (`_build_child_kwargs` → `model`, `override_provider`,
  `override_reasoning_effort`, `override_service_tier`), filtered against the host builder's signature (`:915-920`).
- Persisted per member: `roster.model/provider` (`_runner/spawn.py:576-580`), re-used on cold wake
  (`_runner/child_turn.py:809-826`).

**Measured:** 3 resolution layers (arg → tier → profile default), 4 fields routed, 1 signature filter that prevents a
host rename from crashing the build.

---

## MOD-02 — Weak / local model tool-call failure modes — `FRICTION`, P2

**Finding:** Normalisation is good for JSON-shaped mistakes and weak for Python-repr and advisory-value mistakes: a
`['a','b']` list becomes two garbage paths, `int("3.7")` silently becomes `0`, and `_parse_bool("maybe")` /
`_text(dict)` raise into the handler.

**Evidence**
- `_tools/common.py:618-639` — `_unwrap_args` unwraps `{"arguments"/"input"/"args"/"params": ...}`, including nested
  JSON strings; invalid JSON returns `{}` (silently empty args).
- `_tools/common.py:679-696` — `_str_list`: JSON array → list; otherwise split on `,`; no Python-repr handling.
- `_tools/common.py:668-677` — `_int` falls back to the default on any failure (`int("3.7")` → default).
- `_tools/common.py:641-655` — `_parse_bool` raises `ValueError` for unknown strings; `:657-666` — `_text` raises for
  dict/list.

**Measured** (probe `probe_mod.py`):
```
_str_list('["a/b.py","c/d.py"]')   -> ["a/b.py","c/d.py"]         ✅
_str_list("['a/b.py','c/d.py']")   -> ["['a/b.py'", "'c/d.py']"]  ❌ garbage paths, silently accepted
_str_list('[{"path":"a.py"},…]')   -> ["{'path': 'a.py'}", …]     ❌
_parse_bool("maybe")               -> ValueError                   ❌ hard failure
_int("3.7", 0)                     -> 0                            ❌ silent zero
_text({"a":1}, "summary")          -> ValueError                   ❌
_unwrap_args('{"arguments": "{…}"}')-> parsed dict                 ✅
_unwrap_args("{not json")          -> {}                           ❌ silent empty
```
5 of 8 weak-model shapes are mishandled — 3 silently (worse than an error).

---

## MOD-03 — 32k context local model survival — `SOLID`, P3

**Finding:** No overflow before Turn 1: a compiled packet is ~1 KB and the whole 9-schema set is ~5.2k tokens, 17% of a
32k window; the packet budget itself is derived from the model's window.

**Evidence**
- `_policies/capability.py:777-783` — `PACKET_DEFAULT_CONTEXT_WINDOW = 32_000`, `PACKET_WINDOW_SHARE = 0.40`,
  `PACKET_CHARS_PER_TOKEN = 3.5`, min 6,000 / max 120,000 chars.
- `_runner/spawn.py:787-792` — a cold-relaunch packet is scaled to the model that will read it
  (`_policies.packet_context_budget(str(m_now.get("model")))`).
- Schema promotion: `_runner/hermes_bridge.py:631-638` + `:851-859` — only the permitted hive schemas are promoted, and
  the `tool_search`/`tool_describe`/`tool_call` bridge is stripped when nothing deferred remains (`:834-847`).

**Measured** (probe `probe_topo.py`): `ALL_SCHEMAS` = **18,229 chars ≈ 5,208 tokens** (the question's 3,570 figure is a
tighter tokenizer; the plugin's own 3.5 chars/token rule gives 5,208); packet = 1,007 chars ≈ 288 tokens;
packet + schemas ≈ **5,496 tokens = 17.2% of 32,000**; budget for a 32k model = 32,000 × 0.40 × 3.5 = **44,800 chars**.

---

## MOD-04 — Reasoning-token accounting & timeouts — `SILENT_BUG`, P2

**Finding:** Nothing measures `reasoning_content`; liveness during a think is inferred from stream `updated_ts`, with a
**120 s** default budget (300 s only for `terminal`/`browser_exec`/`execute_code`) — so a provider that buffers reasoning
and emits no deltas for 120 s looks stalled, while a 180 s *streamed* think is fine.

**Evidence**
- `_watchdog/state.py:38-39` — `HEARTBEAT_DEFAULT_S = 120.0`, `HEARTBEAT_LONG_TOOL_S = 300.0`; `:47`
  `_LONG_RUNNING_TOOLS = {terminal, browser_exec, execute_code}`.
- `_watchdog/discovery.py:156-162` — a peer session is live while `now - updated_ts < limit`, where `limit` is the long
  budget only if an active tool is long-running; `has_tools` is required for the long path.
- `_hub/live_stream.py:812` — `"reasoning.delta"` is a tracked event, so streamed reasoning refreshes `updated_ts`.
- `_runner/stream_callbacks.py:321` — `reasoning.available` (the buffered/non-streaming shape) is handled only at the
  end (`if ev == "reasoning.available" and not streamed_reasoning["seen"]`).
- No reader of `thinking_since_ts` in `_watchdog/` (`grep thinking` → `discovery.py:151,171` phase names only); it is a
  `/state` display field (`_board/members_liveness.py:271`, `escalations.py:568-660`).

**Measured:** 120 s default vs a 60–180 s reasoning range → up to 60 s of a legit think sits past the default; 0 code
paths read `reasoning_content` length or a "thinking" phase to extend the grace; 3 tool names get 300 s.

---

## MOD-05 — Provider error taxonomy — `FRICTION`, P2

**Finding:** Auth/payment/unavailable/unreachable/quota are classified and never burn `step.attempt` (quota first tries
a model fallback), but `ContextWindowExceeded` has no class of its own and falls into the generic park-and-escalate path.

**Evidence**
- `_runner/hermes_bridge.py:270-337` — 5 regex classes + status codes; `classify_provider_outage` returns
  `{kind, status, reason, burns_attempt: False, park: "paused_provider", resume: "resume_on_command"}`.
- `_runner/child_turn.py:900-948` — quota → write `roster.model/provider` and re-wake with
  `"Model hit rate/quota limit; switched to fallback model"` (`:930`); then `outage = classify_provider_outage(exc)`
  → `_pause_for_provider_outage(...)` (`:943-948`).
- Fall-through: `_runner/child_turn.py:949-953` — `roster_park(..., next_state="error")` +
  `_escalate_runner_failure(...)` for anything unclassified (context-window, tool-schema, decode errors).
- Auth (`401`), payment (`402`), `5xx`, refused connection are all covered (`:270-290`); a provider-side
  `ContextWindowExceeded` string matches none of the five patterns.

**Measured:** 5 outage classes / 0 for context-window; `burns_attempt=False` on all classified outages; 1 generic
`next_state="error"` fall-through.

---

## MOD-06 — Zero-price / custom endpoint cost caps — `SILENT_BUG`, P2

**Finding:** With `max_cost_usd_default` defaulting to `0.0` — and `0.0` meaning *unlimited* — a local/custom endpoint
where `cost_usd` stays `0.0` has no cost ceiling at all, and nothing else bounds a runaway lane except per-step attempts.

**Evidence**
- `_policies/config.py:55` — `"max_cost_usd_default": 0.0`.
- `_hooks/config.py:299` — `clamp_nonneg_float(_cfg_get("max_cost_usd_default", 0.0), 0.0, allow_zero_unlimited=True,
  max_val=None)` — zero explicitly means unlimited.
- `commands.py:1540-1542` — the cap is only applied at scope creation (`args["max_cost_usd"] = cost_cap`), so a scope
  created with 0 inherits no ceiling.
- Budget display/freeze logic keys on `max_cost > 0`: `_board/steps_overview.py:124-134` (`pct_used = 0` when
  `max_cost <= 0`, status never `freeze_100`).
- Campaign budgets behave the same: `_bus/campaigns_audit.py:505-506` (`if max_cost > 0 and total >= max_cost`).

**Measured:** 1 cost ceiling, opt-in, default `0.0 = unlimited`; 3 enforcement sites all gated on `> 0`; 0 token/turn
ceiling tied to price. A zero-price endpoint therefore has **no** runaway brake of any kind from this subsystem.

---

## MOD-07 — Same-model-family blindness — `SOLID`, P3

**Finding:** Author/judge family is recorded and an alternate-family judge is auto-selected from the configured tiers
when one exists — the anti-sycophancy routing the question asks for is built.

**Evidence**
- `_runner/spawn.py:448-478` — for `profile.can_judge` and no explicit model: infer the author's family (from
  `verify_of_step`/`target_step_id`, else the newest `author_model_family` in the scope), build candidates from the
  `reasoning/coding/vision/fast` tiers plus `candidate_models`, then `select_cross_family_judge_model(author_fam, cands)`
  and adopt the pick only when `infer_model_family(picked) != author_fam` (`:472-478`).
- `_runner/spawn.py:479-491` — the chosen model's family is written to `steps.author_model_family`.
- Detection of the residual case: `_bus/verification.py:226-234` records `same_model_family_warnings`
  (`{scope_id, step_id, step_name, judge_session, model_family}`) in the verification summary.
- `_runner/hermes_bridge.py:189-201` — the tier plumbing is the same one MOD-01 exercises.

**Measured:** 2 hooks (auto-reroute, warn) + 1 persisted column; routing is a no-op only when the candidate pool is
single-family (then the warning fires).

---

## MOD-08 — Parallel rate-limit thundering herd — `SOLID`, P3

**Finding:** There is a single shared AIMD bucket with a lock and a persisted cooldown, so 8 simultaneous 429s halve the
leaf cap once per hit and every lane sleeps against the same `cooldown_until` — no synchronized retry storm.

**Evidence**
- `_runner/runtime_kv.py:250-273` — `note_rate_limit_backoff`: `new_lim = max(1, cur // 2)`, `consecutive_429 += 1`,
  exponential `delay = min(30, 2**(n-1))`, `cooldown_until = max(existing, mono + delay)`.
- `_runner/runtime_kv.py:276-305` — additive recovery: `+1` every 2 clean requests, reset to unlimited at the cap.
- `_runner/runtime_kv.py:308-321` — `_effective_leaf_concurrency_cap` = `min(base_cap, aimd_limit)`;
  `_aimd_cooldown_remaining_s`.
- `_runner/child_turn.py:624-630` — before acquiring semaphores, `time.sleep(min(cd_rem, 5.0))`, then the global and leaf
  semaphores.
- `_runner/runtime_kv.py:201-247` — hydration/persistence into `runtime_kv` key `global:aimd`, so a restart respects an
  active cooldown.

**Measured:** 1 bucket (`_AIMD_STATE`), 1 lock, 1 persisted key; 3 call sites (`child_turn.py:881,888`,
`wake_steer.py`); cap floor 1. Caveat worth naming to the architect: the bucket is **global, not per provider key**, so
a 429 from one provider throttles lanes pinned to a healthy provider.

---

## MOD-09 — Mid-session model switch — `SILENT_BUG`, P2

**Finding:** `/model` does not reach a warm teammate (its child was built with one model and is reused), and the one
path that *does* switch a model mid-life — the quota fallback — rewrites `model`+`provider` and re-wakes the **same**
`child_session`, replaying provider-specific history across providers.

**Evidence**
- Warm reuse: `_runner/child_turn.py:559-567` (`child_box[0]` becomes `active_child`), `:714` (`if active_child is None:
  build`). No comparison of the live child's model against config/roster.
- Cold wake uses the **roster** model, not the current config: `_runner/child_turn.py:809` (`orig_model =
  str(m_now.get("model"))`) → `:826`.
- The switch: `_runner/child_turn.py:900-936` — `UPDATE roster SET model = ?, provider = ?` (`:920`) then
  `wake_teammate(..., "Model hit rate/quota limit; switched to fallback model — continue your task.")` (`:926-936`) on
  the same `canon_sid`.
- Resume path: `_runner/child_turn.py:715-719` opens the stored child session (`stored_child_session`,
  `ConversationRequest`) — i.e. the transcript continues; nothing strips provider-specific blocks
  (`grep "thinking_blocks|strip_provider|normalize_history"` → none).

**Measured:** 2 model-switch entry points (config tier at build; quota fallback at wake), 1 of which reuses a session
across providers; 0 history-normalisation steps.

---

## MOD-10 — Structured verdict parsing reliability — `SILENT_BUG`, P1

**Finding:** A step that declares `required_fields: ["verdict_data"]` (or `structured_output`) can **never** be
submitted successfully: validation flattens those containers into the merged dict, so the required key itself never
exists — and the refusal message recommends exactly those names.

**Evidence**
- `_tools/submit.py:153-201` — `_validate_contract_requirements`:
  `req_fields` from `packet.required_fields` + `args.required_fields` + `schema.required` (`:161-171`);
  `merged` starts from `structured_payload`, then **flattens** `verdict_data` / `structured_output` via
  `merged.update(d_val)` (`:175-181`); the checks then look for `rf` in `merged` and report
  `"missing required field {rf!r}"` (`:183-186`).
- Refusal text names the broken fields: `_tools/submit.py:604` —
  `"Include the required structured fields (verdict_data/checks/structured_output/artifacts_produced) and resubmit."`
- Second gate with the same code path: `_tools/submit.py:947-958` (`status == "done"`).
- Type checking is strict but sane: `:189-200` (`"score": "9"` vs `number` → error).

**Measured** (probe `probe_mod.py`, packet `required_fields = ["summary","checks","verdict_data"]`):
```
submit({verdict:"PASS", summary:"looks good"})                       -> ["missing 'checks'", "missing 'verdict_data'"]
submit({…, checks:["a"], verdict_data:{score:9}})                    -> ["missing 'verdict_data'"]   ← unsatisfiable
submit({…, verdict_data:{score:"9"}})                                -> ["missing 'verdict_data'", "field 'score' must be number"]
submit({verdict:"PASS"}, {})  (no declared fields)                   -> []
```
The third row is the proof: the container is validated by its *contents* but required by its *name*. A verifier
following the tool's own advice loops until attempts run out.

---

## Cross-cutting notes for the architect

- **The seam is smaller than the codebase.** TOOL-10 measures 14 static imports + 16 dynamic module paths; everything
  else is plugin-owned. A port target (another agent harness) needs 5 capabilities, not 143 files.
- **Two systemic shapes recur:** (a) an exact-name/kind table where a policy was intended (`WRITE_TOOLS`,
  `_LONG_RUNNING_TOOLS`, `allowed_toolsets`, `verification_oracles`), and (b) a container whose *name* is required while
  its *contents* are flattened (`MOD-10`, and the same pattern in `merged.setdefault` at `submit.py:179-181`).
- **Failure is loud where it is cheap and silent where it is expensive:** provisioning refusals are precise
  (PROJ-01/02, PROJ-09), while the git-commit and contract paths swallow (PROJ-08, MOD-10).

## Probe index (all read-only, all outside the tree)

| probe | answers |
|---|---|
| `…\scratch\probe_tool_01.py` | TOOL-01, TOOL-02, TOOL-03 |
| `…\scratch\probe_topo.py` | TOPO-01, TOPO-03, MOD-03 (+ packet body) |
| `…\scratch\probe_proj_git.py` | PROJ-01, PROJ-02, PROJ-04 |
| `…\scratch\probe_proj_03.py`, `…_03b.py` | PROJ-03 |
| `…\scratch\probe_proj_nested.py` | PROJ-09, TOOL-10 census |
| `…\scratch\probe_mod.py` | MOD-02, MOD-10 |
