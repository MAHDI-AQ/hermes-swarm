# Document Production Blueprint

Use this blueprint for Non-Git folders producing reports, spreadsheets, presentations, or structured data files.

## Recommended Posture

- `posture`: `standard`
- `workspace_mode`: `isolated_copy` (or `shared_scoped` for disjoint output paths)

## Execution Flow

1. Assign each writer a disjoint output filename or subdirectory under `owned_paths`.
2. Pass generated `.docx`, `.xlsx`, `.pptx`, `.json`, `.csv`, or `.xml` paths in `produced_artifacts` during `swarm_submit` so deterministic artifact integrity checks run automatically.
3. Run a final synthesis packet depending on all draft packets to assemble the master deliverable and verify numeric consistency across tables.
4. Use `swarm_control(action="undo")` to roll back cleanly if a Non-Git integration needs revision.
