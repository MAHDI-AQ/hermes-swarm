# Strict TDD Blueprint

Use this blueprint when every implementation change must pair with an independent verifier pass.

## Recommended Posture

- `posture`: `adversarial`
- `pattern`: `generator_critic`

## Execution Flow

1. Provide concrete `acceptance_criteria` (`C1..Ck`) and an explicit `verify_cmd` on every work packet during `swarm_plan`.
2. `pattern: "generator_critic"` automatically appends a read-only `role: "verifier"` packet (`verify-<worker_id>`) depending on each builder packet.
3. Builder prose is stripped from verifier dispatch context so each verifier evaluates only frozen Turn-0 criteria against ground-truth diffs and test results.
4. Allow at most one targeted fix cycle (`retry_count <= 1`); record unresolved issues in the Run Ledger `dead_ends` and `HANDOVER.md`.
