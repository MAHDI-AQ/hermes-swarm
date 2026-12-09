# Worktrees, Tier-3 Approvals & Oracle Custody

## Git Worktree-per-Worker Pool (`isolation_mode`)

- **`auto`** (default): Provisions isolated git worktrees (`swarm/<scope>/<lane>`) for parallel writers when inside a git repo, falling back to disjoint `shared_claims` on non-git directories.
- **Strict Confinement**: When a worker has a `worktree_path`, writes are confined to that worktree and its own `scratch` directory — writes to `project_root` or sibling worktrees are blocked.
- **Merge Queue & Semantic `refinery`**: On `hive_submit(outcome="done")`, worktree branches enqueue for serial rebase onto the integration branch; conflicts escalate cleanly to a `refinery` arbitrator.

## 4-Tier Parameter-Bound Approval Gates

- **Tier-3 Irreversible / External Actions** (`git push --force`, `git reset --hard` on non-swarm branches, `gh release create`, `terraform apply`, `wrangler deploy`, `kubectl delete`, non-localhost `curl -X POST/DELETE`):
  - **Interactive sessions**: Prompts with a parameter-bound `rule_key` (`swarm:tier3:<args_sha256[:16]>`) so approving one action never grants blanket permission.
  - **Overnight campaigns (`tier3_overnight_policy="queue"`)**: Fail-closed block + queues the request in the **Morning Approval Queue** (`pending_external_actions`) for human `[Approve]` / `[Reject]` review.

## Oracle Custody & Tamper-Evident `audit_chain`

- **Oracle Anti-Tamper (`oracle_anti_tamper=true`)**: Builders cannot delete/weaken `assert`/`expect` checks or add `pytest.mark.skip`/`xfail`/`.skip(` inside `oracles/` or `oracle_manifest_json` paths without an approved `oracle_amendment` review.
- **Cross-Family Jury & `race_group`**: Judges prefer a distinct model family from the author; speculative `race_group` tournaments adopt the winning branch atomically.
- **SHA-256 `audit_chain`**: Every gate block/approval is hash-chained (`prev_hash -> entry_hash`, zero raw secrets) and flags `possible_prompt_injection` on `>=5` blocks/60s by one worker.
