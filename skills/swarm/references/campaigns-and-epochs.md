# Loops-Within-Loops: Campaigns & Epochs

Use **Campaigns** for massive, multi-hour, or self-replenishing goals spanning multiple epochs (`Plan -> Implement -> Verify -> Reflect -> Replenish -> Checkpoint`).

## Campaign Modes (`hive_scope(action="campaign_open", ...)`)

- **`bounded`** (default): Runs up to `max_epochs` (`default_epoch_cap`, default `10`) and stops cleanly when the backlog is empty and all verification gates pass.
- **`metric`**: Evaluates `target_metric` after each epoch and continues while the metric improves toward the target.
- **`overnight`**: Self-replenishing autonomous loop bounded by `max_epochs`, `max_wall_seconds`, and `max_cost_usd` (`max_cost_usd_default`).

## Epoch Lifecycle & Backlog Progression

1. **Inner Loop (Warm Micro-Swarm)**: Keep teammates warm across `QA -> Fix -> Re-Verify` cycles via `hive_task` cyclic `edges` (`max_loops`) so KV-cache stays hot.
2. **Wave-to-Epoch Progression**: Link `backlog_item_id` when spawning steps (or update completed items), and always call `hive_scope(action="campaign_next_epoch")` at the end of a wave when `campaign_pending_backlog > 0` so `current_epoch` and `backlog_items` stay accurate.
3. **Institutional Memory Capsule (`<= 6 KB`)**: At each epoch boundary, checkpoint verified work and launch `E_{k+1}` with fresh contexts seeded only by the bounded capsule + `backlog_add` / `backlog_list` queue.

## 4 Circuit Breakers & Blast-Radius Budgets

1. **Oscillation (`A -> B -> A`)**: Detects reverting diffs or re-broken tests and pauses/rotates.
2. **Diminishing Returns**: Halts (`converged`) after 3 consecutive epochs with `< epsilon` progress.
3. **Consecutive Failures**: Pauses after 2 consecutive failed/unverified epochs.
4. **5D Blast-Radius Budget**: Tracks USD cost, uncached tokens, wall seconds, file churn, and tool errors (`80%` soft warn, `100%` hard freeze -> pause).

## Control & Morning Executive Brief

- Pause or resume anytime via `/swarm-pause`, `/swarm-resume`, `hive_scope(action="campaign_pause" | "campaign_resume")`, or the Desktop **Campaign Trajectory Strip**; review `morning_digest.md` for epoch-by-epoch deltas.
