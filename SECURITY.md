# Security Policy

## Supported versions

| Version | Status |
|---|---|
| `27.0.0` (annotated tag `v27.0.0`, tag object `08c9372` → commit `5aad76d`) | Current release. Security fixes are considered on a best-effort basis; the tag is the only artifact (no GitHub Release, no marketplace listing). |
| `v26.0.0` (annotated tag on the release commit) | Previous release. The tag is the artifact (no GitHub Release, no marketplace listing). |
| `v25.1-invisible-plumbing` branch | Development only. Not a supported release; do not deploy it as one. |
| `v25.0.0` (annotated tag at `d13d2d5`) | Previous release; tagged but not published (no GitHub Release, no marketplace listing). |
| `< 25.0.0` | Not supported. Upgrade before reporting. |

The source version is `27.0.0` and `v27.0.0` is the current tag (`v27-engine-perfection` is the branch it was cut from); the `v25.0.0` gate passes with one signed P1 exception (OS-02). A fix may land on the development
branch before it is available in a tagged release; the branch name alone is not a support promise.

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

In scope:

- Python code under `packages/plugin/` (tools, hooks, policies, storage, runner, watchdog, Board API).
- The Hermes Desktop bundle under `packages/desktop/` (`src/*.js`, `plugin.js`, build script).
- `scripts/install.py`, `scripts/uninstall.py`, and `scripts/check_tool_namespaces.py`.
- Bundled skills under `packages/plugin/skills/`.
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
