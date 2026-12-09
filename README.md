# Hermes Swarm (`hermes-swarm`)

Dynamic, session-bound multi-agent orchestration and Agentic Development Environment (ADE) for Hermes. Stays dormant (`$0` / zero DB writes) on simple single-step chats and activates a three-tier team inside your session when complex multi-step work calls for it:

1. **Vision-Only Primary** — the chat session keeps high-level vision, goals, and user acceptance without solo-coding or self-verifying.
2. **`@coordinator` (+ optional `@lead` / `@planner` / `@secretary` helpers)** — plans the DAG, spawns and reassigns domain specialists in parallel waves, tracks blockers, and closes verified work.
3. **Domain Specialists (`26` roles)** — `coder`, `architect`, `strategist`, `designer`, `documenter`, `verifier`, `auditor`, `breaker`, `debugger`, `security`, `perf`, `devops`, `researcher`, `librarian`, `briefer`, `analyst`, `editor`, `critic`, `synthesizer`, `refinery`, and `chore`.

## Key Capabilities (`v19.0.0`)

- **9 Disjoint `hive_*` Tools** (`hive_scope`, `hive_spawn`, `hive_post`, `hive_inbox`, `hive_submit`, `hive_memory`, `hive_artifact`, `hive_task`, `hive_review`) with Loose-In/Strict-Out deferred-tool schemas, batch `hive_spawn(workers=[...])`, batch `hive_scope(action="retire", targets=[...]|target="all_settled")`, `hive_scope(action="audit_verify"|"approvals_list"|"approval_resolve")`, `hive_task(action="adopt_winner")`, and `hive_review(ab_swap=...)`.
- **Git Worktree-per-Worker Pool & Serial Rebase (`merge_queue`)** — isolated `swarm/<scope_id>/<lane_name>` worktrees pinned to `base_sha` with secret-filtered `.worktreeinclude` / junction hydration, non-git `shared_claims` fallback, fast-path rebase onto `swarm/<scope_id>/integrate`, and semantic `refinery` conflict handoff.
- **11 Universal Pluggable `DomainPack`s** (`software`, `science.lit`, `quant.ml`, `legal.compliance`, `strategy.product`, `creative.studio`, `ops.sre`, `edu.curriculum`, `l10n.global`, `hw.engineering`, `exec.cos` + custom `packs/*.yaml`) with adaptive UI vocabulary, domain-native artifact schemas, and 3-layer verification oracles.
- **4-Tier Guardrails, SHA-256 `audit_chain`, Oracle Custody & Tournaments** — parameter-bound Tier-3 approvals (`swarm:tier3:<sha>`), overnight Morning Approval Queue (`pending_external_actions`, `POST /approvals/resolve`), tamper-evident SHA-256 `audit_chain` + JSONL epoch receipts (`GET /audit/verify`, `>=5`/60s denial spike detection), oracle anti-test-tampering custody, `sycophancy_guard`, `citation_oracle_failed`, `race_group` Best-of-N tournaments, and cross-family judge routing.
- **Loops-Within-Loops Epoch Engine, FTS5 `hive_memory`, 15-Key Settings & Mission Control Cockpit** — `bounded`/`metric`/`overnight` campaigns, `<= 6 KB` Epoch Capsules, 4 circuit breakers, zero-token `evaluate_step_edges`, 5D blast-radius budgets, 15 `config_schema` settings, `DomainPack` + `✓ Chain Verified` + Morning Approval Queue cards, and `64×64` `crispEdges` pixel-art mascots.

## Layout

```text
packages/plugin/    Python plugin: SQLite bus, tools, hooks, policies, watchdog, dashboard API, skills
packages/desktop/   Hermes Desktop plugin: in-session band, 5-tab ADE panel, 64×64 pixel mascot engine
scripts/            install.py, uninstall.py, and check_tool_namespaces.py
LICENSE             MIT License
CHANGELOG.md        Versioned release notes
```

## Install

```bash
python scripts/install.py
```

This copies the runtime plugin into `$HERMES_HOME/plugins/hermes-swarm`, the desktop UI into `$HERMES_HOME/desktop-plugins/hermes-swarm`, and the bundled `swarm` skill into `$HERMES_HOME/skills/swarm`, excluding test suites and caches, and enables `hermes-swarm` in `config.yaml`.

Open a new chat session to load the plugin tools and hooks, and reload the Hermes Desktop app to mount the cockpit UI.

## Verification

```bash
pytest packages/plugin/tests -q --tb=short
node packages/desktop/tests/surface.test.mjs
node packages/desktop/tests/browser_verify.mjs
python scripts/check_tool_namespaces.py --ours packages/plugin/plugin.yaml
```

## Versions

**`packages/plugin/plugin.yaml` is canonical**: `packages/plugin/__init__.py` (`VERSION`), `packages/plugin/bus.py` (`VERSION`), bundled skill frontmatter (`SKILL.md`), and `packages/desktop/.hermes-package.json` (`plugin.js`) are verified in lockstep (`17.0.0`).

## License

MIT — see [LICENSE](LICENSE).
