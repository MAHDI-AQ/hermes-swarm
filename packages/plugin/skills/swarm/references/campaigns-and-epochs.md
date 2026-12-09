# Loops-Within-Loops: Campaigns & Epochs

Use **Campaigns** for massive, multi-hour, or self-replenishing goals that span multiple epochs (`Plan -> Implement -> Verify -> Reflect -> Replenish -> Checkpoint`).

## Campaign Modes (`hive_scope(action="campaign_open", ...)`)

- **`bounded`** (default): Runs up to `max_epochs` (`default_epoch_cap`, default `10`) and stops cleanly when the backlog is empty and all verification gates pass.
- **`metric`**: Evaluates `target_metric` after each epoch and continues while the metric improves toward the target.
- **`overnight`**: Self-replenishing autonomous loop bounded by `max_epochs`, `max_wall_seconds`, and `max_cost_usd` (`max_cost_usd_default`).

## Epoch Lifecycle & Context Rotation

1. **Inner Loop (Warm Micro-Swarm)**: Inside epoch `E_k`, keep teammates warm across `QA -> Fix -> Re-Verify` cycles via `hive_task` cyclic `edges` (`max_loops`) so KV-cache stays hot.
2. **Epoch Boundary (`hive_scope(action="campaign_next_epoch")`)**: Checkpoint verified work, build a bounded **Institutional Memory Capsule** (`<= 6 KB` of invariants, architecture map, metric delta, and next backlog slice), and launch `E_{k+1}` with fresh contexts so context rot never accumulates.
3. **Self-Replenishing Backlog**: Add/inspect discovered work via `hive_scope(action="backlog_add" | "backlog_list")`; deduplication tombstones prevent re-suggesting rejected items.

## 4 Circuit Breakers & Blast-Radius Budgets

1. **Oscillation (`A -> B -> A`)**: Detects reverting diffs or re-broken tests and pauses/rotates instead of looping.
2. **Diminishing Returns**: Halts (`converged`) after 3 consecutive epochs with `< epsilon` progress.
3. **Consecutive Failures**: Pauses after 2 consecutive failed/unverified epochs.
4. **5D Blast-Radius Budget**: Tracks USD cost, uncached tokens, wall seconds, file churn, and tool errors (`80%` soft warning, `100%` hard freeze -> pause).

## Control & Morning Executive Brief

- Pause or resume anytime via `/swarm-pause`, `/swarm-resume`, `hive_scope(action="campaign_pause" | "campaign_resume")`, or the Desktop **Campaign Trajectory Strip**.
- Review `morning_digest.md` (and Desktop **Morning Executive Brief Card**) for epoch-by-epoch deltas, remaining backlog, and budget status.
