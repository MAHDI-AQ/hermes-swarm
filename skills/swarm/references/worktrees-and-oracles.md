# Worktrees, Tier-3 Approvals & Oracle Custody

## Git Worktree-per-Worker Pool (`isolation_mode`)

- **`auto`** (default): Provisions isolated git worktrees (`swarm/<scope>/<lane>`) for parallel writers when inside a git repo, falling back to `shared_claims` on non-git directories (`ops`/`verifier`/`auditor` can use `shared_claims` when inspecting the main checkout).
- **Auto-Commit & Automatic Handback**: Writers do not need manual `git commit` ceremony — `hive_submit(outcome="done")` auto-commits and enqueues the worktree branch into `merge_queue` AND mirrors newly-created/modified deliverables (including gitignored PNGs/logs/reports) into the CAS blob vault (`hive_artifact`) and main workspace on `integrate`/`close`.
- **Strict Confinement**: Worktree workers are confined to their own `worktree_path` and `own_scratch` — writes to `project_root` or sibling worktrees are blocked.

## 4-Tier Parameter-Bound Approval Gates

- **Tier-3 Irreversible / External Actions** (`git push`, `git reset --hard` outside `swarm/` branches, `gh release create`, `terraform apply`, `wrangler deploy`, `kubectl delete`, non-localhost mutating `curl`):
  - **Interactive**: Parameter-bound `rule_key` (`swarm:tier3:<args_sha256[:16]>`).
  - **Overnight (`tier3_overnight_policy="queue"`)**: Fail-closed block + queues into the **Morning Approval Queue** (`pending_external_actions`).

## Oracle Custody & Tamper-Evident `audit_chain`

- **Oracle Anti-Tamper (`oracle_anti_tamper=true`)**: Builders cannot delete/weaken `assert`/`expect` checks or add `pytest.mark.skip`/`xfail`/`.skip(` inside `oracles/` or `oracle_manifest_json` paths without an approved `oracle_amendment` review.
- **SHA-256 `audit_chain`**: Hash-chains gate blocks/approvals (zero raw secrets) and flags `possible_prompt_injection` on `>=5` blocks/60s.
