# ADE Mission Control: Replay, Fork, Flamegraph & Playbooks

## Time-Travel Replay & Counterfactual Fork

- **Replay (`/swarm-replay <seq>` or Desktop `GraphTab` scrub bar)**: Reconstructs `messages`, `steps`, `facts`, `events`, and `git_tree_sha` up to `seq <= N` without mutating the live swarm.
- **Counterfactual Fork (`hive_scope(action="fork", from_seq=N, steer_note="...")` or `[Fork from #seq]`)**: Branches a new `scope_id` seeded with historical `facts` and `git_base_sha` at `seq`, plus an optional steering override.

## Critical-Path Flamegraph & Pod Steering

- **Flamegraph (`enable_flamegraph_spans=true`)**: Inspects per-member span durations, token usage, and the critical path in Desktop `GraphTab` (`Flamegraph` mode).
- **Pod-Level Live Steering**: Pause, resume, or whisper to an entire `WorkstreamCard` pod (`[Pause Pod]`, `[Resume Pod]`, `[Whisper]`) without halting sibling pods.
- **Contract-Net Affinity & Dynamic Morphing (`dynamic_topology_morph=true`)**: Tasks prefer warm idle teammates with overlapping paths; steps failing `>=2` verifications or exceeding `70%` budget recommend morphing into `[scout -> 2x race_group -> critic]` or a `@lead` pod.

## Opt-In Isolated Playbooks (`playbooks_opt_in=false`)

- Disabled by default; when enabled, injects at most `3` sanitized bullets (`<=120` tokens) from isolated `playbooks.db` and mines anonymized patterns into `quarantined` rules on `scope_close` (never touching `MEMORY.md` or `USER.md`).
- Direct agent reads/writes to `playbooks.db` are strictly blocked across all sessions.
