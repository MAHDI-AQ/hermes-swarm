# 3-Tier File Brain, Leases & Long-Horizon Continuity

The on-disk brain keeps work recoverable across compaction and session restarts. Each seat owns only its own files:

- Primary: `.swarm/brain/NORTH_STAR.md` and `ledger.json`.
- `@coordinator`: `.swarm/brain/coordinator/PLAN.json` and `FOCUS.md`.
- `@lead`: `.swarm/brain/workstreams/<ws>/WS_PLAN.md`.
- Worker/Judge lease (`$SWARM_LEASE_DIR`): `COMPASS.md`, `CHECKLIST.json`, `NOTES.md`, `raw_logs/`.

Practical loop:
1. In long-horizon lease mode (especially when resuming), read `COMPASS.md` and `CHECKLIST.json`; in RAM-ephemeral mode skip lease/scratchpad files (objective and dead ends are injected in memory). Record ruled-out dead ends in `NOTES.md` under `Ruled-Out Dead Ends` when using disk leases so a retry does not repeat a failed hypothesis.
2. Put commands and acceptance checks in `CHECKLIST.json`; mark an item done only with proof (`exit 0`, artifact path, hash).
3. When context compacts, the active seat capsule restores `$SWARM_LEASE_DIR`, objective and `COMPASS.md` pointer. Re-read desk files instead of relying on chat memory.
4. Long runs write a shift handover entry per session (`HANDOVER.md`) and a ledger record per verified milestone. Start a new session with the handover packet instead of replaying old turns.
5. On `scope_close`, settled leases are folded up and removed; helpers are stateless and get no lease directory.

Large terminal output is spilled to `$SWARM_LEASE_DIR/raw_logs/cmd_<seq>.log` with a short failure digest; read the spill file with `read_file`/`search_files` rather than re-running the command.
