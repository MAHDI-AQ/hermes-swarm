# Domain Playbooks

## Full-Stack Web & Desktop Apps

- **Split by vertical/layer boundary**: e.g., `backend` (`api/`, `db/`, `tests/api/`) and `frontend` (`src/ui/`, `src/state/`, `tests/ui/`) plus a dedicated `qa` (`verifier`/`critic`) lane.
- **Port & process hygiene**: Always record chosen ports and PIDs in `hive_post` or `hive_memory(action="write", key="env_runtime", ...)` and tear down background servers with `process_manage(action="kill")` before `hive_submit`.
- **Prefer `patch` over `write_file`**: Use targeted `patch` edits on existing source files to avoid clobbering sibling changes and minimize diff noise.

## CLI, Libraries & Systems Code

- **Contract-first**: Lock public interfaces, schemas, and error types via `hive_task(action="plan_steps", ...)` and `hive_memory(action="write", ...)` before batch-spawning `coder` lanes with `hive_spawn(workers=[...])`.
- **Isolated test runs**: Each lane runs targeted unit tests for its owned module; `verifier` runs the combined integration suite.

## Research, Audits & Large Codebase Exploration

- **Read-only fan-out**: Batch-spawn `researcher` / `librarian` lanes with `read_only=True` partitioned by directory or subsystem.
- **Synthesize cleanly**: Store large intermediate tables or logs as `hive_artifact` outputs or scratch files; post a concise structured summary in `hive_submit`.

## Environment & Shared Knowledge

- Save cross-lane runtime facts (venv path, test runner, local service URLs) via `hive_memory(action="write", key="env_runtime", ...)` rather than repeating them in every `hive_spawn` brief.
- Never write swarm status, task IDs, or ephemeral scratch paths into global user `MEMORY.md` or bundled `skills/`.
