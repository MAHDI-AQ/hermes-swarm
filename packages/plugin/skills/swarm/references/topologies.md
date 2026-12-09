# Swarm Topologies & Team Sizing

Choose the smallest topology that gives independent ownership and an adversarial verification pass.

## Topology Presets (`default_topology`)

- **`minimal`** (2–3 agents): Root/Lead + 1–2 `coder` workers + 1 `verifier`. Best for focused 2–3 file fixes.
- **`managed`** (4–8 agents): Dedicated `coordinator` + optional `architect`/`researcher` + 2–5 `coder` lanes with disjoint `allowed_paths` + 1 integrated `verifier`/`critic`.
- **`triad`** (3 agents per unit): `coder` + `verifier` + `critic` for high-risk or security-sensitive changes.
- **`auto`**: Start `minimal` for small tasks; promote to `managed` when work splits across >=3 independent boundaries.

## Cyclic `edges_json`, Integration & Limits

- **`hive_task` DAGs & `edges_json`**: Declare `depends_on` for ordering and `edges` (`[{on: "fail", target: "coder", max_loops: 2}]`) for deterministic QA->Fix cycles so routine retries run with 0 coordinator LLM turns.
- **Integrate without manual `ops`**: Call `hive_scope(action="integrate")` to fast-path merge `merge_queue` branches onto `swarm/<scope>/integrate` in Python; spawn `@refinery` only when conflicts occur.
- **Concurrency & Tree Limits**: `max_concurrent_children` (default `8`, `1–32`), `tree_cap` (default `32`, `4–64`).

## Coordination Rules

1. **Disjoint `allowed_paths`**: Never assign overlapping writable globs to two `coder` lanes; coordinate shared interfaces via `hive_task` and `hive_post`.
2. **Event-driven turns**: Never run `sleep` loops in `terminal`; end your turn cleanly to wake on `hive_post` / `hive_submit`.
3. **One-line handoffs**: Keep `hive_post` updates concise (`scope`, `changed_files`, `checks_run`, `blocker`).
