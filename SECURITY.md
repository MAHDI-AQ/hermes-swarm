# Security Policy

## Supported versions

| Version | Status |
|---|---|
| `0.36.0` (`main` trunk, unified Marketplace root package) | Current development line (pre-release). Security fixes land on `main` on a best-effort basis; `plugin.yaml` is the single source of truth for version. |
| `v0.30.0` (annotated tag, release commit `a9cfbd2`) | Previous released tag with published GitHub Release. |
| `v0.29.0` (annotated tag, release commit `6cb41cf`) | Earlier released tag (Wave 29.6 benchmark waived). |
| `v0.28.0` and earlier (`v0.27.x`, `v0.26.0`, `v0.25.0`) | Historical tags mapped in [docs/VERSION-MAP.md](docs/VERSION-MAP.md). Upgrade before reporting. |

The canonical source version in `plugin.yaml` is `0.36.0` (pre-1.0 semver `0.<minor>.<patch>` permanently; legacy `27.0.0`/`28.0.0` tags are mapped in [docs/VERSION-MAP.md](docs/VERSION-MAP.md)). A fix may land on `main` before it is available in a tagged release; the branch name alone is not a support promise.

## Reporting a vulnerability

Use a **GitHub Security Advisory** for this repository:

<https://github.com/MAHDI-AQ/hermes-swarm/security/advisories/new>

Private vulnerability reporting was disabled on this repository when checked on 2026-12-11. If the
advisory form is unavailable to you, open a minimal public issue that says only that you need a
private security channel, with **no vulnerability details, payloads, logs, or hostnames**. A
maintainer will move the report to a private channel.

Do not send credentials, tokens, private keys, or personal data in a report. Use synthetic values
and the smallest reproduction that demonstrates the issue.

There is no bug bounty and no guaranteed response time. Reports are acknowledged and triaged on a
best-effort basis by the maintainers.

## Scope

In scope (unified repository root layout):

- Python plugin runtime at the repository root (`__init__.py`, `*.py`, `_board/`, `_brain/`, `_bus/`, `_guard/`, `_hooks/`, `_host/`, `_hub/`, `_hygiene/`, `_oracles/`, `_policies/`, `_protocols/`, `_runner/`, `_se/`, `_spaces/`, `_stewards/`, `_tools/`, `_watchdog/`, and `dashboard/`).
- The Hermes Desktop bundle source under `desktop-src/` (`src/*.js`, `build.mjs`) and the built bundle `desktop/plugin.js`.
- Repository scripts under `scripts/` (`bump_version.py`, `dev-link.py`, `check_tool_namespaces.py`, `verify_doc_truth.py`, `rollback.py`, `support_bundle.py`).
- Bundled skills under `skills/` (`swarm`, `swarm-cooperation`) and blueprints under `packs/`.
- Local authorization and path-confinement behavior in the dashboard API and CAS/attachment serving.
- Approval, claim, oracle, and audit-chain logic intended to stop a worker from bypassing QA or
  escalating its own privileges.

Out of scope:

- `hermes-agent` core, Hermes Desktop host internals, and the gateway outside this plugin's routes.
- Model providers and the content they return.
- Third-party plugins, skills, MCP servers, and tools.
- Your project code, generated worktrees, and artifacts after they are written to disk.
- An attacker who already has the same OS account, shell access, or ability to edit the installed
  plugin or `$HERMES_HOME` configuration.
- Physical access, stolen unlocked devices, and social engineering.

## What is not a vulnerability

- The agent running a command, editing a file, or calling a tool that the user requested or approved.
- A model producing incorrect, insecure, or low-quality code. Treat model output as untrusted data;
  the plugin provides verification workflows, not a guarantee of correctness.
- Expected behavior when a documented safety setting is disabled (for example, a config value that
  turns off a gate, or a user who explicitly approves a Tier-3 action).
- Denial of service caused by intentionally enormous local inputs, a hostile local database, or a
  user who deletes or corrupts `$HERMES_HOME`.
- Missing hardening that requires a local attacker to already control the process, the Python
  environment, or the installed files.
- Vulnerabilities in upstream Hermes Agent or a model provider. Report those to their maintainers.

## Handling and disclosure

- Reports are validated against the current `main`/release line where possible.
- A confirmed issue gets a regression test before or with the fix when the behavior is testable.
- Credit is given in the release notes unless the reporter asks to remain anonymous.
- Please allow time for a fix and a release before public disclosure. There is no fixed embargo
  period; coordinate through the advisory.

## Related documents

- [PRIVACY.md](PRIVACY.md) — local data, retention, and deletion.
- [docs/SUPPORT-MATRIX.md](docs/SUPPORT-MATRIX.md) — what is actually tested.
- [CONTRIBUTING.md](CONTRIBUTING.md) — how to submit a fix.
