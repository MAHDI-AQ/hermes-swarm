# 00 — v24 Facade Map & Post-Decomposition Layout

> **Status:** authoritative for `hermes-swarm` `24.0.0` (branch `v23-production-hardening`, 2026-12-11).
> Dossiers `01`–`06` remain accurate about behavior, invariants, and data flows, but their
> `file:line` references describe the **v23 monoliths before Wave 3**. Use this map to resolve
> any path or line reference into the post-decomposition module.

## Why the facades exist

Every public top-level module (`bus.py`, `tools.py`, `hooks.py`, `intent_guard.py`,
`runtime_state.py`, `loop_driver.py`, `board_state.py`, `dashboard/plugin_api.py`) is now a
thin facade (20–155 L). A facade:

1. imports its cohesive submodules,
2. installs a `ModuleType` subclass in place so attribute reads forward and
   `monkeypatch.setattr(facade, name, value)` propagates to the owning submodule,
3. keeps bare / `spec_from_file_location` imports working for `_kit.load()` and tests.

`RuntimeState` is a single dataclass singleton published as
`sys.modules["_hermes_swarm_shared_runtime_v24"]`; scalar globals are real data descriptors on
the facade, not mirrored copies.

## Old → new module map

| v23 module | v24 facade | Submodules |
|---|---|---|
| `bus.py` (8,687 L) | `bus.py` (20 L) | `_bus/{pool,lineage,blobs,scopes,scope_ops,steps,steps_dag,roster,messaging,claims,memory_artifacts,reviews,verification,campaigns_audit,governance}.py` |
| `tools.py` (9,103 L) | `tools.py` (70 L) | `_tools/{common,confinement,confinement_roots,scope,scope_lifecycle,spawn,spawn_warm,messaging,tasks,submit,collab}.py` |
| `hooks.py` (4,629 L) | `hooks.py` (57 L) | `_hooks/{opt_in,tier3_oracle,telemetry_budget,post_tool,pre_tool,pre_llm,lifecycle}.py` |
| `runtime_state.py` (3,321 L) | `runtime_state.py` (42 L) | `_hooks/{state,config,db_conn,db_queries,session_maps,activity,telemetry_store}.py` |
| `intent_guard.py` (3,632 L) | `intent_guard.py` (31 L) | `_guard/{paths,js_scan,shell_lex,python_ast,storage_paths,primary_gates}.py` |
| `loop_driver.py` (7,669 L) | `loop_driver.py` (62 L) | `_runner/{state,runtime_kv,stream_callbacks,hermes_bridge,work_packet,worktrees,worktrees_git,worktrees_handback,cancel_steer,child_turn,spawn,wake_steer,wait_member,outer_loop}.py` |
| `board_state.py` (7,434 L) | `board_state.py` (77 L) | `_board/{room_auth,labels,telemetry_shared,watermarks,steps_overview,workstreams,members_liveness,artifacts_board,blackboard,graph_timeline,escalations,base_slices,projection}.py` |
| `dashboard/plugin_api.py` (4,676 L) | `dashboard/plugin_api.py` (155 L) | `dashboard/{auth,attachments,ws_transport,sse_shim,routes_read,routes_write}.py` |

## Import rules (do not regress)

- A submodule that needs a **top-level plugin module** must resolve it through
  `_import_parent_sibling(...)` or the facade reference, never `from . import bus` /
  `from . import runtime_state` — inside `_tools`, `.` is `_tools`, and a suppressed
  `ImportError` silently disables the feature (this exact bug produced the Wave 3.2
  config-default and watchdog-start regressions).
- `bus_ref` / `tools_ref` proxies bind after the facade is installed; never import the facade
  from a submodule at module scope.
- `plugins` load once per session: source edits need a new chat after install; config edits
  need a gateway restart.

## Measured deltas

| Metric | v23 | v24 |
|---|---:|---:|
| Backend Python | 57,488 L | 67,755 L |
| Largest module | 9,103 L (`tools.py`) | 1,816 L (`event_hub.py`) |
| Facade size | n/a | 20–155 L |
| Python modules `<=1,100` L | 8 of 20 | 106 of 109 |
| API / schema version | Board API 3, schema 8 | unchanged |
| Tests | 240 collected | 317 collected |

Raw LOC rose (+10,267) while coupling and blast radius fell; the consultation's LOC-reduction
projection was not met and is recorded honestly in `docs/ARCHITECTURE.md §2.1`.

## Verification receipt (v24.0.0)

- `pytest packages/plugin/tests -q`: **315 passed, 2 skipped, 0 failed**.
- `node packages/desktop/build.mjs`: `node --check OK`, `23,067` L / `22` modules.
- `surface.test.mjs`: `ALL CHECKS PASSED`.
- `browser_verify.mjs`: EN + AR RTL passes, `0` overflow / console / page errors.
- `live_gateway_e2e.py`: real `uvicorn` + WS/SSE + Playwright plugin mount pass.
- `scripts/check_tool_namespaces.py`: `9` `hive_*` vs `7` `swarm_*`, `0` collisions.

## v25 addendum (branch `v25-production-readiness`, not released)

The three oversized modules from v24 are now facades too:

| v24 module | v25 facade | v25 subpackage |
|---|---|---|
| `watchdog.py` (1,792 L) | 24 L | `_watchdog/{state,discovery,sweep,nudges,retention,service}.py` — max 709 L |
| `event_hub.py` (1,816 L) | 25 L | `_hub/{core,live_stream,sidecar,telemetry}.py` — max 974 L |
| `policies.py` (1,446 L) | 22 L | `_policies/{profiles,aliases,config,capability}.py` — max 631 L |

Measured on the v25 branch: runtime Python `68,603` L across `127` modules, largest module `974` L, every
runtime module `<=1,100` L; `367` tests collected, `364 passed / 3 skipped`. The splits are
facade-preserving and behavior-neutral; the `+848` L is scaffolding plus security hardening. `ROLE_ALIASES` is measured at `111`
(previous docs said `104`).
