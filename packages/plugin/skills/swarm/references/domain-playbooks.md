# Domain Playbooks

## Full-Stack Web & Desktop Apps

- **Split by vertical/layer boundary**: e.g., `backend` (`api/`, `db/`, `tests/api/`) and `frontend` (`src/ui/`, `src/state/`, `tests/ui/`) plus a dedicated `qa` (`verifier`/`critic`) lane.
- **Port & process hygiene**: Always record chosen ports and PIDs in `hive_post` or `env_runtime` memory; tear down background servers with `process_manage(action="kill")` before `hive_submit`.
- **Prefer `patch` over `write_file`**: Use targeted `patch` edits on existing source files to avoid clobbering sibling changes and minimize diff noise.

## CLI, Libraries & Systems Code

- **Contract-first**: Lock public interfaces, schemas, and error types in `hive_plan` before fanning out `coder` lanes.
- **Isolated test runs**: Each lane runs targeted unit tests for its owned module; `verifier` runs the combined integration suite.

## Research, Audits & Large Codebase Exploration

- **Read-only fan-out**: Spawn `researcher` / `librarian` lanes with `read_only=True` partitioned by directory or subsystem.
- **Synthesize via `blobs/`**: Store large intermediate tables or logs in the lane's `scratch` or `hive_post` blob attachments; post a concise structured summary in `hive_submit`.

## Environment & Shared Knowledge

- Save cross-lane runtime facts (venv path, test runner flags, local service URLs) in `env_runtime` (`memory`) rather than repeating them in every `hive_spawn` brief.
- Never write swarm status, task IDs, or ephemeral scratch paths into global user `MEMORY.md` or bundled `skills/`.
