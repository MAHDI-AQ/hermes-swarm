# Hermes Swarm

**Zero-config, SDK-pure multi-agent orchestration for Hermes Agent — elastic flat-to-pyramid scaling, byte-stable prompt-cache prefixes, dual Git/Non-Git workspace isolation, and a lightweight Desktop cockpit.**

[![Version 1.0.8](https://img.shields.io/badge/version-1.0.8-blue.svg)](plugin.yaml)
[![Hermes SDK](https://img.shields.io/badge/Hermes%20SDK-%3E%3D1.1.0-7c3aed.svg)](docs/reference/configuration-and-tools.md)
[![Python 3.11+](https://img.shields.io/badge/python-%3E%3D3.11-3776ab.svg)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-16a34a.svg)](LICENSE)

Hermes Swarm (`hermes-swarm`) is a 100% plugin-only extension built strictly on the official public `hermes_sdk` Python API and `@hermes/plugin-sdk` Desktop surface. It adds zero Python runtime dependencies, performs zero core overrides, stays completely out of the way during normal chats, and scales cleanly from small 2-worker parallel tasks to multi-tier pyramid runs across both Git repositories and Non-Git research folders.

## Architecture at a Glance

```mermaid
flowchart LR
    user["User (/swarm command)"] --> coord["Coordinator (@coordinator)"]
    coord --> plan["swarm_plan & swarm_dispatch"]
    plan --> prefix["Byte-Stable Prefix Engine"]
    prefix --> deleg["Hermes Core (delegate_task)"]
    deleg --> ad["Optional: advanced-delegation (option / profile)"]
    deleg --> flat["Flat Pool (M <= 12)"]
    deleg --> pyr["Pyramid Leads & Workers (M > 12)"]
    flat --> ws["Dual Workspace Engine (Git Worktree / Non-Git Scoped)"]
    pyr --> ws
    ws --> yield["Compact WorkPacketResult (<= 600 tok) + .swarm/artifacts/"]
    yield --> integ["swarm_integrate & SQLite Store"]
    integ --> api["REST API (/api/plugins/hermes-swarm/state)"]
    api --> ui["Hermes Desktop Cockpit (Sidecar)"]
```

## 60-Second Zero-Config Quickstart

1. **Install and enable from GitHub (Hermes Agent `>= 1.1.0`):**

   ```bash
   hermes plugins install MAHDI-AQ/hermes-swarm --enable
   ```

2. **Verify plugin health (optional):**

   ```bash
   hermes plugins doctor hermes-swarm --ci
   ```

3. **Run your first swarm in any Hermes chat (CLI, Gateway, or Desktop):**

   ```text
   /swarm Refactor the authentication middleware, add integration tests for token expiry, and update the API docs.
   ```

No plugin configuration is required. Hermes Swarm automatically:
- Reads your concurrency ceiling `M` directly from Hermes core `delegation.max_concurrent_children` (single source of truth).
- Selects **Flat** parallel dispatch when `M <= 12` or proportional **Pyramid** scaling (`@coordinator -> @lead -> @worker`) when `M > 12`.
- Detects whether your workspace is a Git repository (**Git Worktree Mode**), a plain folder (**Non-Git Workspace Mode**, zero `git init` required), or an SSH/Docker backend (**Remote Scoped Mode**).
- Uses your active Hermes model route standalone, or maps logical roles seamlessly if `advanced-delegation` is installed.
- Supports multi-wave dependency DAGs (`depends_on`), advisory import-coupling checks, pure-stdlib verification oracles, Blinded Verifier checks, 1-shot Conflict Refinery recovery, staged Action Outbox approvals, empirical FinOps telemetry, and one-click `undo` rollbacks — all without adding extra tools, hooks, or settings.

## Three Real-World Workflows

### 1. Software Engineering & Game Development (Git Worktree Mode)

In any Git repository, Hermes Swarm isolates parallel writers inside `.swarm/worktrees/<run_id>/<worker_id>` with explicit `owned_paths` and `read_only_paths` boundaries. Before landing changes, `swarm_integrate` runs a conflict dry-run via `git merge-tree`, surfaces any overlapping edits clearly, and prunes temporary worktrees cleanly across Linux, macOS, and Windows.

```text
/swarm Implement the inventory serialization system in src/inventory/, build the HUD inventory grid in src/ui/inventory/, and add save-load regression tests in tests/inventory/.
```

### 2. Scientific & Academic Research (Non-Git Workspace Mode)

Working in a folder of PDFs, datasets, spreadsheets, or LaTeX/Markdown drafts that is not a Git repository? Hermes Swarm never forces `git init`. In Non-Git Workspace Mode, each worker writes strictly to `.swarm/workspaces/<run_id>/<worker_id>/` or disjoint `owned_paths` guarded by write-scope locks and SHA-256 pre/post provenance manifests, returning compact `WorkPacketResult` summaries while spilling full evidence reports to `.swarm/artifacts/<run_id>/`.

```text
/swarm Analyze the three experiment CSV tables in data/, cross-check findings against the papers in references/, and draft a structured methods-and-results summary in reports/synthesis.md.
```

### 3. Multi-Model Routing with `advanced-delegation`

Hermes Swarm never registers a competing delegation provider. Install Nous Research's official `advanced-delegation` plugin alongside `hermes-swarm` and map logical swarm roles to your named `model_map` options or `profile_routes` profiles in `~/.hermes/config.yaml`:

```yaml
delegation:
  max_concurrent_children: 10
  backend: model_map
  backends:
    model_map:
      default: balanced
      options:
        - name: deep
          description: "Complex architecture, synthesis, and conflict resolution"
          provider: anthropic
          model: claude-opus-4-6
        - name: balanced
          description: "General implementation and code review"
          provider: anthropic
          model: claude-sonnet-4-5
        - name: fast
          description: "High-throughput scouting, tests, and formatting"
          provider: openrouter
          model: google/gemini-2.5-flash

plugins:
  config:
    hermes-swarm:
      role_routes:
        coordinator: deep
        lead: deep
        builder: balanced
        reviewer: balanced
        researcher: fast
      fallback_to_default_route: true
```

When `delegation.backend: model_map` is active, `swarm_dispatch` populates per-task `option` values on `delegate_task`. When `profile_routes` is active, it populates per-task `profile` values. If `advanced-delegation` is absent or a route is refused, `fallback_to_default_route: true` falls back cleanly to your default Hermes model.

## Desktop Cockpit

When opened in Hermes Desktop, `desktop/plugin.js` (importing strictly `@hermes/plugin-sdk` and `react`) defaults to automatic **Sidecar** placement (`host.openWorkspace` tool-panel) on active swarm runs — leaving the chat composer clear except for a compact reopen pill if you close the sidecar — and also supports live switching to `composer` or `chat` overlay placement plus `statusBar.right`, `palette`, `keybinds` (`mod+alt+s`), and Settings. It surfaces:

- **Concurrency & Topology Badge:** Live `Active / M` workers and `Flat` vs `Pyramid` mode.
- **Workspace Mode Badge:** `Git Worktree`, `Non-Git Workspace`, or `Remote Scoped` plus conflict and scope health status.
- **Per-Worker Route & Model Badge:** Active `advanced-delegation` route label, model, and provider (or standalone `Default` model), plus per-worker `Report` inspection.
- **Wave Gantt, History/Artifact/Outbox Drawer & One-Click Undo:** Inline height-capped `<svg>` DAG wave timeline, past-runs and artifact inspector (`GET /api/plugins/hermes-swarm/artifact`), worker-staged Action Outbox approve/dismiss controls with payload previews, and a one-click `Undo` button when rollback state is available.
- **Context & Cache Efficiency + Circuit-Breaker Alerts:** Prompt-cache hit percentage, structured yield token savings, and immediate `role="alert"` banners for `402` billing/quota halts, `429` rate-limit backoffs with `Retry-After`, or merge conflicts.
- **64x64 HD Pixel-Art Living Mascots & WAAPI Animations:** Crisp `crispEdges` pixel-art role personas across thinking, writing, reviewing, coordinating, standby (`coffee`/`phone`/`music`), wave celebration, and `402`/`429`/conflict reaction states, animated via GPU-composited `transform`/`opacity` WAAPI loops that automatically pause on `document.hidden`, respect `prefers-reduced-motion: reduce`, and cap live animations at 12 spotlight cards so 36-worker Pyramid runs stay smooth at 60 FPS.
- **Gamification Telemetry HUD & Display Modes:** Floating `+N steps` and `+N tok` delta pop-ups, progressive XP bar with rank titles, completion streaks, achievement badges, wave completion celebrations, interactive Mascot Studio preview, and `"Full" | "Compact" | "Minimal"` display presets persisted strictly through `@hermes/plugin-sdk` `ctx.storage`.

## Documentation

| Guide | Purpose |
|---|---|
| [Architecture Overview](docs/architecture/overview.md) | Scaling math (`M`), byte-stable prompt-cache prefix invariance, structured `WorkPacketResult` yields, and `hermes_sdk` composition |
| [Workflows: Git & Non-Git Research](docs/guides/workflows-git-and-research.md) | Playbooks for software repositories, game development, scientific/academic non-Git research, and read-only codebase audits |
| [Providers & `advanced-delegation`](docs/guides/providers-and-advanced-delegation.md) | Recipes for cloud providers (Anthropic, OpenAI, DeepSeek, Gemini, OpenRouter), local engines (`vLLM`, `SGLang`, `llama.cpp`, `Ollama`), and `advanced-delegation` |
| [Configuration & Tools Reference](docs/reference/configuration-and-tools.md) | Complete specification for all 7 settings, 5 slash commands, 6 tools, `WorkPacketResult`, and Dashboard REST API |
| [Marketplace Catalog Entry](docs/plugin-catalog-hermes-swarm.yaml) | Official `NousResearch/hermes-agent` `plugin-catalog` manifest template |
| [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [Privacy](PRIVACY.md) · [Changelog](CHANGELOG.md) | Contributor setup, security boundary, local-first privacy guarantees, and release notes |

Canonical version in `plugin.yaml`: `1.0.8`. Licensed under the [MIT License](LICENSE).
