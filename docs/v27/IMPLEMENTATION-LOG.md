# v27 implementation log

The only place where v27 work is recorded. A row is filled from a command that ran in this tree, or it
stays empty. There is no evidence in this file yet: the branch `v27-engine-perfection` was cut from
`4d85bad` and no wave has recorded a result. Work that is merely in flight in the working tree is not a
result and does not belong here until its wave owner records the command and its output.

Plan, wave definitions and invariants: [`README.md`](README.md) ·
[`docs/consultation/v27.md`](../consultation/v27.md) · [`docs/ROADMAP.md`](../ROADMAP.md).

## Wave status

`Owner` is the lane handle that owns the wave, assigned by `@coordinator` at launch; `unassigned` is the
honest value until then. `Status` is one of `not recorded` (no evidence row yet), `in progress`,
`blocked`, `done`. Files that appear in the working tree without an evidence row do not change a status.

| Wave | Scope | Owner | Files | Tests | CI | Status |
|---|---|---|---|---|---|---|
| **1** | Test-suite acceleration and deterministic foundation (`SIMP-09`, `FRIC-08`, `G4`) | unassigned | — | — | — | not recorded |
| **2** | Ground-truth verification and anti-gaming (`VER-01`–`VER-10`, `CTX-08/09`, `PROJ-06/08`, `MOD-10`, `TOPO-05`, `SILENT-03`) | unassigned | — | — | — | not recorded |
| **3** | Agent experience: tools, topology, context, models, friction (`TOOL`, `TOPO`, `PROJ`, `MOD`, `CTX`, `FRIC`) | unassigned | — | — | — | not recorded |
| **4** | Lifecycle integrity, silent bugs, CLI parity, Cockpit (`SILENT`, `LIFE2`, `UX`, `OBS`, `SIMP-03/07`) | unassigned | — | — | — | not recorded |
| **5** | `SwarmBench` 10 → 15, CI gate parity, `v27.0.0` release | unassigned | — | — | — | not recorded |

## How a row is filled

- **Files** — the paths the wave actually changed, relative to the repository root. A path that was
  planned but not touched does not belong here.
- **Tests** — the exact command and its result line (e.g. the `pytest` command and its `N passed, M
  skipped` summary, or `node packages/desktop/tests/surface.test.mjs` → `ALL CHECKS PASSED`). A claimed
  test that has no command in this cell is not evidence.
- **CI** — the run id / URL, the jobs that ran, and their conclusion. `local only` when the wave was
  never pushed.
- **Status** — moves to `done` only when every exit condition in the wave map has a line in the *Wave
  evidence* section below. `blocked` names the blocker and the next action in the same cell.
- Live proof, when a wave claims one, follows the workspace rule: isolated `HERMES_HOME` or a throwaway
  container, no host mutation, torn down afterwards. It is recorded with the commands that produced it.

## Wave evidence

### Wave 1 — test-suite acceleration and deterministic foundation

- [ ] `conftest.py` module-global resets audited (`_RUNTIME_CONFIG`, `_KNOWN_COLD_SESSIONS`,
      `_SUSPENDED_SCOPES`, `_ACTIVE_LANES`, `subprocess.Popen` monkeypatch, `_POOL`, `EVENT_HUB`, env)
- [ ] Suite passes serially and under `pytest -n auto` with per-worker temp roots
- [ ] Golden git-repository template replaces per-test `git init`/commit subprocesses
- [ ] `git submodule` probes skipped when `.gitmodules` is absent
- [ ] Full-suite wall time recorded before and after

Evidence: —

### Wave 2 — ground-truth verification and anti-gaming

- [ ] One shared workspace-binding helper used by cold spawn, warm reassignment, wake and judge dispatch
- [ ] Judges get a detached inspection worktree of the candidate/integrate tree, hydrated for tests
- [ ] Read-path virtualization active for read-only judges; write guards unchanged
- [ ] Combined-tree verification before `project_root` moves, with `integration_evidence` bound to the tree SHA
- [ ] Judge packets carry base SHA, candidate SHA, bounded unified diff and the test-integrity banner
- [ ] Version/help/noop probes rejected as evidence
- [ ] `hive_submit` returns `worktree_commit_failed` instead of a false `ok`; large/binary/notebook guards
- [ ] `verdict_data` / `structured_output` container keys validate
- [ ] Blind isolation, review quorum/veto, profile verification modes, `needs_info` loop
- [ ] `DomainPack` knowledge oracles executable; `require_visual_qa` wired with before/after screenshots

Evidence: —

### Wave 3 — agent experience

- [ ] Priority-directive wake inbox with watermark rule (no steer evicted by chatter)
- [ ] Post-compaction re-arm of step, role, workspace, `allowed_paths`, acceptance/evidence commands
- [ ] Contradictory batching bullets and duplicated QA taxonomy unified in the work packet
- [ ] `facts_fts`-ranked memory; `playbooks.db` Reflexion loop closed
- [ ] Cold-chat token diet: trimmed schemas, `defer="never"` only on `hive_scope`, lazy lexers
- [ ] `skills` and parent `mcp-*` toolsets inherited; `inherited_mcp` / `dropped_toolsets` in spawn output
- [ ] Segmented MCP read classification; policy-based workspace-write detection; structured-tool evidence
- [ ] Multimodal image handoff; per-lane port leases; exact process attribution; hung-thread release; `host_adapter`
- [ ] Map-reduce fan-in digest; race comparison packet; child-scope integration; pause/resume step persistence
- [ ] Workflow templates and the `P3` three-turn path
- [ ] Unborn `HEAD`, pre-dirty trees, nested subrepos, polyglot hydration
- [ ] Resilient argument parsing, reasoning heartbeat budget, context-window classification, token ceilings, live model switch

Evidence: —

### Wave 4 — lifecycle, CLI parity and Cockpit

- [ ] Honest YAML config status plus `record_internal_warning` counters visible in support bundle and `/state`
- [ ] 40-hex historical commit SHA stored and passed as `git_base_sha` on fork
- [ ] Atomic same-repo dual-tab `workspace_locks` in `session_lineage.db`
- [ ] Autonomous campaign round advancement and `morning_digest`
- [ ] Pod pause, `worktrees` table sync, `EVENT_HUB` protected events, claim holders, pool FD cap
- [ ] Partition retention, vanished workspace, HEAD divergence on resume/reopen, branch GC, bus-relative paths
- [ ] `/swarm-goal` mid-flight course correction; `/swarm reply|approve|reject|fork|retire|nudge|pin|pod`; no Desktop-only strings
- [ ] Plain-English copy, CLI phase lines, rich close digest, root-level notifications, RTL, in-app settings
- [ ] Error boundaries per tab/canvas with reload card; `waiting_reason` explainability banner
- [ ] Patch ordering, responsive breakpoints, diff virtualization, flamegraph edges, `scope_metrics_json`, IIFE module closure in `build.mjs`

Evidence: —

### Wave 5 — bench expansion, CI parity, release

- [ ] Bench rows 11–15 implemented and green
- [ ] Tagged-run receipts archived under `docs/v27/receipts/`
- [ ] CI runs `browser_verify.mjs` and `check_tool_namespaces.py`; `host-doctor` resolves the real `hermes` version
- [ ] Tracked scratch `notes.md` removed; `CHANGELOG.md`, `ARCHITECTURE.md`, `SUPPORT-MATRIX.md`, `ROADMAP.md` updated before the tag
- [ ] Annotated `v27.0.0` tag cut; version lockstep holds across `plugin.yaml`, `__init__.py`, `bus.py`, both `SKILL.md` files and `.hermes-package.json`

Evidence: —
