# Hermes Swarm (`hermes-swarm`)

A **100% plugin-only** multi-agent orchestration plugin for Hermes Agent. Your chat session stays the
**Vision-Only Primary** — it owns the goal and the final call without editing code itself — while a
`@coordinator` plans the work, spawns specialist teammates in parallel, and independent verification
gates every landing. Everything runs with your own tools, models, and Git — nothing to host, nothing
to patch.

**Current version:** `0.27.1`, released as the annotated tag `v0.27.1` (memory-guard patch on `v0.27.0`). Install from a checkout — see
[Try it in 60 seconds](#try-it-in-60-seconds) — and check
[Compatibility and support](#compatibility-and-support) for tested hosts.

---

## Why it exists

- **Governance is the substrate.** Teammates cannot quietly mark their own work done: roles, file
  claims, independent read-only verdicts, human-only `needs_you`, and append-only messages are built
  into the coordination store, not layered on as prompts.
- **Verified work, not confident work.** "Verified" means an independent judge inspected and executed
  the real candidate or integrated tree — not that a worker said it was finished.
- **Human control stays simple.** You state a goal in your own words. You can pause, steer, resume,
  approve, reject, undo, or stop at any point, from the chat or the CLI, and walk away while it runs.

## What you get

### Verified delivery

- Judges work in a detached inspection worktree at the coder's unmerged commit and receive the base
  SHA plus a bounded diff; authors and owners never judge their own work.
- High-risk review roles are blinded with strict quorum and veto; multi-lane merges are tested on the
  integration tree before the project root moves.
- Executable domain oracles, headless visual QA, and in-submit checks catch failures in the same turn
  a worker submits them.

### Orchestrated teams

- The Primary session owns the goal, a `@coordinator` plans the task DAG and reassigns specialists in
  parallel waves, and teammates work in isolated Git worktrees with event-driven file claims.
- Nine public `hive_*` tools cover scopes, teammates, messages, memory, artifacts, tasks, review, and
  submission; two bundled skills teach the protocol to the agents.
- Profiles scale the team from a small squad to a large division; campaigns advance rounds autonomously
  within cost and epoch caps, while human steering always outranks chatter.
- Wake inbox and post-compaction re-arm keep a worker's paths, goal, and inherited tools after context
  compaction. Mid-run human edits are respected and merged around, never overwritten.

### Resilient host operation

- Admission follows the host-reported capacity profile instead of hard-coded limits, queues work
  instead of truncating it, and refuses deadlocking waits.
- Provider rate limits or connection failures, laptop sleep gaps, and unrecognised MCP tools degrade
  into resumable waits rather than burned attempts; non-Git folders run on a shadow Git repository.
- A local SQLite store holds scopes, steps, claims, verdicts, artifacts, and a verifiable audit chain.
  Board updates are event-driven, with no idle polling.
- **Zero edits to Hermes Agent core.** The plugin registers tools, hooks, commands, skills, and routes
  through the host's public plugin API, with feature detection and stock-host fallbacks.

### Reversible landing

- `/swarm undo` returns the project root to its Git base SHA while preserving the scope's integration
  branch; partial harvest lands only the workstreams that verified.
- Every verified close emits a completion receipt; `/swarm export` writes a secret-redacted proof
  capsule, and learned repository facts are promoted only on verified closes and only when opted in.
- `scripts/rollback.py` returns to a previous release with a schema-compatibility probe, and the
  uninstaller removes both plugin halves and bundled skills without deleting your project or data.

### CLI and Desktop cockpit

- `/swarm <goal>` is the whole entry point; `/swarm status`, `pause`, `resume`, `stop`, and `help`
  cover the rest. Every Desktop action — reply, approve, reject, fork, retire, and campaign control —
  is also reachable from the CLI/SSH path.
- An optional Hermes Desktop plugin adds a live board, member grid, capacity strip, artifact viewer,
  graph and flamegraph views, settings, and RTL support.
- The tools and hooks work fully from the Hermes CLI and gateway without the cockpit.

### Packaging and installation

- One manifest (`packages/plugin/plugin.yaml`) declares the tools, hooks, commands, config schema, and
  bundled skills; the desktop half is a separate, versioned Hermes Desktop package.
- A single installer script copies both halves and the bundled skills, updates `config.yaml`, and
  records SHA-256 hashes. `--verify` checks file parity, manifest and skill versions, config
  enablement, tool namespaces, and imports.
- Redacted diagnostics (`scripts/support_bundle.py`), rollback, and the release checklist ship with
  the plugin.

## How it works

1. Install the plugin, open a **new** chat, and type `/swarm <goal>`.
2. Your session becomes the Vision-Only Primary: it owns the goal and acceptance, and is hook-enforced
   read-only for implementation.
3. The `@coordinator` plans the DAG, spawns teammates through `hive_spawn`, and tracks progress in the
   local coordination store.
4. Teammates work in isolated worktrees under file claims and submit results. Independent judges
   verify the real tree, and the scope closes only through that gate.
5. Verified changes land in your project — or stay on the scope branch until you ask. The optional
   Desktop cockpit reads the same Board API v3 state.

It is not a hosted service, a replacement for Hermes Agent, or a general workflow engine.

## Try it in 60 seconds

First clone the repository (the default branch carries the `0.27.1` tree), then install the plugin
(Python with `PyYAML` is the only extra prerequisite beyond Hermes Agent):

```bash
git clone https://github.com/MAHDI-AQ/hermes-swarm.git
cd hermes-swarm
python scripts/install.py
```

Open a **new** chat and type a goal after `/swarm`:

```text
/swarm add a settings page with tests
```

A knowledge-work goal works the same way:

```text
/swarm turn my meeting notes into a one-page brief
```

That is the whole contract. `/swarm status` says where it is, `/swarm pause` gives you your own tools
back, `/swarm resume` carries on, and `/swarm stop` ends it. You can close the chat while it works —
the optional Swarm panel flags anything that needs you. New here?
[docs/QUICKSTART.md](docs/QUICKSTART.md) is the five-minute walkthrough.

## Prerequisites

| Requirement | Notes |
|---|---|
| **Hermes Agent** | `>=0.21.4` per `packages/plugin/plugin.yaml`; verified against Hermes Agent `1.0.0`. |
| **Python** | CPython with `PyYAML`. Verified with Python `3.11` (test suite) and `3.14.9` (installer and helper scripts). |
| **Hermes Desktop** | Optional. Needed only for the cockpit UI; the plugin works from the Hermes CLI/gateway without it. |
| **Git** | Recommended. Worktree isolation uses Git when available; otherwise the plugin falls back to shared file claims. |
| **Node.js** | Development only, for building or testing the desktop half. Not needed to install or run the plugin. |

The installer and runtime plugin never install packages on their own. Install `PyYAML` in the Python
environment you use to run the scripts. Full tested and unverified combinations are in
[docs/SUPPORT-MATRIX.md](docs/SUPPORT-MATRIX.md).

### Install, verify, uninstall

```bash
python scripts/install.py --dry-run   # show the plan; modify nothing
python scripts/install.py             # install and enable
python scripts/install.py --verify    # SHA-256 parity, manifests, config, versions, namespaces, imports
python scripts/uninstall.py           # remove both halves and bundled skills; disable in config.yaml
python scripts/rollback.py --to <tag>  # return to a previous release (see docs/ROLLBACK.md)
python scripts/support_bundle.py      # redacted diagnostics zip (see docs/SUPPORT-BUNDLE.md)
```

Open a new chat after installing: plugin tools and hooks load at session start. Reload Hermes Desktop
once if you want the cockpit. `uninstall.py` does not delete swarm state under
`$HERMES_HOME/plugin-data/swarm-bus/` or any files in your project; see [PRIVACY.md](PRIVACY.md) for
what is stored and how to remove it.

## Compatibility and support

- **Supported:** Windows 11 x64, macOS, Linux x86_64, and WSL2 with its own `$HERMES_HOME`; Hermes Agent
  `1.0.0`; Python `3.11` for the suite and `3.14.9` for installer/helper scripts.
- **Best effort:** Windows 10, macOS Intel, Linux arm64, Python `3.12`–`3.13`, and Hermes Agent
  `>=0.21.4` below `1.0.0`. macOS TCC-protected paths (`~/Documents`, `~/Library/...`) are a known
  best-effort limitation; see [docs/v25/os02-tcc-exception.md](docs/v25/os02-tcc-exception.md).
- **Not supported:** Hermes Agent `<0.21.4`, a Python environment without `PyYAML`, and releases below
  `0.25.0`.
- **Privacy:** no analytics, telemetry, or phone-home behavior; all swarm state is local. See
  [PRIVACY.md](PRIVACY.md).
- **Security:** see [SECURITY.md](SECURITY.md) for supported versions, scope, and how to report a
  vulnerability privately.

## Roadmap

| Horizon | Status | What it delivered or is building |
|---|---|---|
| **v0.25.0** | Shipped (`v0.25.0` tag) | Production-readiness gate: plugin-only Primary, storage/security/worktree hardening, install matrix, operations tooling. See [docs/v25/plan.md](docs/v25/plan.md). |
| **v0.26.0** | Shipped (`v0.26.0` tag) | Autonomic swarm: elastic auto-sizing, failure reshaping, reversible landing and proof capsules, and the SwarmBench verification suite. See [docs/v26/AUTONOMIC-SWARM-PLAN.md](docs/v26/AUTONOMIC-SWARM-PLAN.md). |
| **v0.27.1** | Shipped (`v0.27.1` tag) | Engine perfection: ground-truth verification, agent-experience upgrades, lifecycle integrity, CLI/Desktop parity, and a broader SwarmBench; the `v0.27.1` patch fixes the global-memory guard false positive. See [docs/v27/README.md](docs/v27/README.md). |
| **v0.28.0** | **In development** on `v28-master` | Plugin SDK and marketplace foundation, `.swarm/` project architecture, 3-tier file brain, long-horizon focus and orchestration upgrades. Wave 28.0 is done; Waves 28.1–28.3 have landed locally and await pushed CI; Waves 28.4–28.23 are not started. See [docs/v28/README.md](docs/v28/README.md). |

The full horizon index, gates, and standing constraints live in [docs/ROADMAP.md](docs/ROADMAP.md).
Release-by-release behaviour changes are in [CHANGELOG.md](CHANGELOG.md).

## Documentation

| Document | What it answers |
|---|---|
| [docs/QUICKSTART.md](docs/QUICKSTART.md) | Five minutes from install to a first result |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Module map, storage, hooks, tools, and Board API |
| [docs/PROFILES.md](docs/PROFILES.md) | Team profiles, seat classes, and capability flags |
| [docs/PLAYBOOKS.md](docs/PLAYBOOKS.md) | Verified repository memory and Reflexion guidance |
| [docs/BOARD-API.md](docs/BOARD-API.md) | Board API v3 contract consumed by the cockpit |
| [docs/SWARMBENCH.md](docs/SWARMBENCH.md) | End-to-end verification scenarios and metrics |
| [docs/MARKETPLACE-CHECKLIST.md](docs/MARKETPLACE-CHECKLIST.md) | Evidence-backed marketplace readiness status |
| [docs/SUPPORT-MATRIX.md](docs/SUPPORT-MATRIX.md) | Tested, best-effort, and unverified host combinations |
| [docs/ROLLBACK.md](docs/ROLLBACK.md) | Upgrade and rollback runbook, exit codes, database probe |
| [docs/SUPPORT-BUNDLE.md](docs/SUPPORT-BUNDLE.md) | Redacted diagnostics bundle and its limits |
| [docs/v27/README.md](docs/v27/README.md) | v27 wave map, invariants, and read order |
| [docs/v28/README.md](docs/v28/README.md) | v28 in-development plan, waves, and hard invariants |
| [docs/VERSION-MAP.md](docs/VERSION-MAP.md) | Legacy version labels mapped to canonical pre-1.0 tags |
| [CONTRIBUTING.md](CONTRIBUTING.md) | Development setup, test commands, and PR expectations |

## Contributing, versions, and license

Development happens on branches cut from tagged releases; see [CONTRIBUTING.md](CONTRIBUTING.md) for
setup, the full test and desktop verification commands, and review expectations. Participation is
covered by [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md), and security reports follow [SECURITY.md](SECURITY.md).

`packages/plugin/plugin.yaml` is canonical for the plugin version. The desktop package manifest,
bundled skill frontmatter, and generated `plugin.js` stay in lockstep with it, and
`scripts/install.py --verify` checks them without rewriting files.

MIT — see [LICENSE](LICENSE).
