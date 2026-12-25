# Workflows: Git Repositories, Game Dev, Non-Git Research & Audits

Hermes Swarm adapts its workspace engine and team topology to the task in front of you. This guide walks through four proven playbooks.

## Playbook 1: Software Engineering Repositories (Git Worktree Mode)

When launched inside a Git repository (`workspace_mode: "auto"` or `"git_worktree"`), each builder receives its own Git worktree under `.swarm/worktrees/<run_id>/<worker_id>` and a disjoint list of `owned_paths`.

### When to Use

- Multi-file features spanning backend, frontend, migrations, and tests.
- Parallel bug fixes across independent modules.
- Refactoring suites where independent verification should run before integration.

### Example Prompt

```text
/swarm Add webhook signature verification:
1. Implement HMAC-SHA256 verification and replay window checks in src/webhooks/verify.py.
2. Wire the middleware into src/api/routes/webhooks.py.
3. Add unit and edge-case tests in tests/test_webhook_verify.py.
4. Update docs/webhooks.md with rotation instructions.
```

### Best Practices

- **State clear file or directory boundaries** in your prompt so `swarm_plan` assigns zero-overlap `owned_paths`.
- **Keep shared contracts pinned first:** If multiple workers depend on a new data class or API schema, mention the interface shape in the `/swarm` goal so all workers code against the same contract.
- **Let `swarm_integrate` handle merges:** Before merging worktree branches, `swarm_integrate` executes a `git merge-tree` dry run. If two packets accidentally touched the same file, the merge-conflict circuit breaker halts cleanly without corrupting your working tree.

## Playbook 2: Game Development & Multi-Subsystem Projects

Game projects combine engine code, gameplay logic, shaders, UI scripts, and large binary assets (`.png`, `.glb`, `.wav`, `.uasset`).

### Recommended Pattern

- **Partition by subsystem:** Assign disjoint ownership such as `src/combat/`, `src/ai/`, `src/ui/`, and `tests/simulation/` across parallel worktrees.
- **Keep binary asset paths `read_only_paths` for code workers:** Prevent accidental re-exports or large binary merge conflicts by granting binary asset folders exclusively to a single asset worker (or leaving them read-only during code sprints).
- **Use `max_total_packets_per_run` and `packet_timeout_s`:** Increase `packet_timeout_s` (for example `900`) when compilation or shader/headless build verification takes several minutes per packet.

### Example Prompt

```text
/swarm Build the crafting system for v0.4:
- Data schema and recipe loader in src/crafting/recipes.ts
- Crafting queue and inventory deduction in src/crafting/engine.ts
- Crafting panel layout and keyboard navigation in src/ui/crafting/
- Deterministic simulation tests in tests/crafting.spec.ts
Keep assets/ read-only.
```

## Playbook 3: Scientific & Academic Research (Non-Git Workspace Mode)

Many high-value workflows happen outside Git: literature reviews, clinical or benchmark data analysis, grant drafting, market research, and multi-notebook synthesis. Hermes Swarm detects non-Git directories automatically — no `git init` is ever required or executed.

### How Isolation Works Without Git

| Mode | Behavior | Best For |
|---|---|---|
| `shared_scoped` | Workers write only inside their assigned `owned_paths` inside the workspace, protected by write-scope locks and SHA-256 pre/post snapshots | Editing distinct chapters, notebooks, or tables in-place |
| `isolated_copy` | Each worker writes inside `.swarm/workspaces/<run_id>/<worker_id>/`, and `swarm_integrate` promotes verified outputs cleanly | Exploratory scripts, statistical runs, and competing draft syntheses |

### Example Prompt

```text
/swarm Conduct a literature and dataset synthesis in this folder:
- Worker 1: Extract sample sizes, methodologies, and effect sizes from papers/2023-2025/ into notes/extraction_table.csv.
- Worker 2: Run descriptive statistics and outlier checks on data/cohort_metrics.csv and write scripts/analyze.py plus charts in figures/.
- Worker 3: Draft the structured Literature & Methods report in report/synthesis.md citing exact files and verified numbers.
```

Each researcher returns a concise `WorkPacketResult` (`<= 600` tokens) summarizing verified findings while storing detailed extraction logs under `.swarm/artifacts/<run_id>/<worker_id>.md`.

## Playbook 4: Read-Only Codebase & Architecture Audits

Parallel read-only sweeps are one of the highest-ROI uses of Hermes Swarm because every worker shares the exact same static prefix (maximizing prompt-cache hit rates) and zero merge conflicts can occur.

### Example Prompt

```text
/swarm Perform a read-only security and reliability audit across this repository (do not edit source files):
- Packet 1: Audit authentication, session handling, and input validation in src/auth/ and src/api/.
- Packet 2: Audit SQLite/database queries, migrations, and concurrency locks in src/db/.
- Packet 3: Audit error handling, retries, and external HTTP timeouts in src/clients/.
Produce a consolidated prioritized findings report with file:line evidence.
```

### Operational Tips for Any Workflow

- Run `/swarm-status` at any point to inspect `Active / M` workers, workspace health, per-worker route/model attribution, and cache efficiency.
- Use `/swarm-pause` if you want to inspect partial outputs before the next wave dispatches, then `/swarm-resume` to continue.
- Use `/swarm-stop` to halt cleanly at any time; completed packets and their spill reports in `.swarm/artifacts/<run_id>/` remain intact.
