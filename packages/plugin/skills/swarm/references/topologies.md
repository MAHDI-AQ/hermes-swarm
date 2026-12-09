# Swarm Topologies & Team Sizing

Choose the smallest topology that gives independent ownership and an adversarial verification pass.

## Topology Presets (`default_topology`)

- **`minimal`** (2–3 agents): Root/Lead + 1–2 `coder` workers + 1 `verifier` (or Lead verifies small scopes). Best for focused 2–3 file fixes or single-module features.
- **`managed`** (4–8 agents): Dedicated `coordinator` + `architect`/`researcher` (optional) + 2–5 `coder` lanes with disjoint `allowed_paths` + `verifier` / `critic`. Best for multi-module apps, full-stack builds, or parallel refactors.
- **`triad`** (3 agents per unit): `coder` + `verifier` + `critic` (or `architect` + `coder` + `verifier`). Best for high-risk or security-sensitive changes where two independent review lenses are required.
- **`auto`**: Start `minimal` for small tasks; promote to `managed` when work splits across >=3 independent file/domain boundaries.

## Concurrency & Tree Limits

- **`max_concurrent_children`** (default `8`, range `1–32`): Maximum active simultaneous child spawns per parent.
- **`tree_cap`** (default `32`, range `4–64`): Maximum total nodes in the swarm tree.
- **`hive_task` DAGs**: Declare `steps` with `depends_on` so blocked downstream lanes wait automatically without idle polling (use `edges` with `max_loops` for cyclic retries).

## Coordination Rules

1. **Disjoint `allowed_paths`**: Never assign overlapping writable globs to two `coder` lanes; coordinate shared interfaces via `hive_task` and `hive_post` before editing.
2. **Event-driven turns**: Never run `sleep` loops in `terminal` to wait for teammates. End your turn cleanly; the runtime wakes you on `hive_post` / `hive_submit`.
3. **One-line handoffs**: Keep `hive_post` updates concise and actionable (`scope`, `changed_files`, `checks_run`, `blocker`).
