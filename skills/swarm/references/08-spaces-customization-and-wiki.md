# Topic Spaces, Project Customization & Self-Healing Wiki

## Spaces and cascade
- Folderless chats run in an isolated Topic Space, not in an accidental working directory. A Topic Space can be promoted to a Named Space for durable work.
- Configuration cascades Global -> Project -> Run. The project layer lives under `.swarm/`: `project.yaml`, `local.yaml`, `PINNED.md`, `brain/`, `roles/`, `workflows/`, `rubrics/`, `templates/`, `wiki/`, `tools/`, `outbox/`.
- `PINNED.md` and project config are cache-stable context; keep them short and factual. Never paste scraped external text into pinned/rule files.

## Wiki and decisions
- `.swarm/wiki/` holds `MAP.md` (structure/traps), `DECISIONS.md` (dated decisions with rationale), `GLOSSARY.md` (terms/translations) and `INCIDENTS/`.
- Before a new architectural decision, search `DECISIONS.md` for a contradictory earlier decision; raise it explicitly instead of silently overriding it.
- Onboarding a repo or space writes a brief map of entry points, commands, landmines and conventions.

## Customization
- `project.yaml` / `local.yaml` set domain profile, topology defaults, verification posture, routes and budgets. Local overrides stay private and out of reports.
- Bundled skills and installed plugin files are read-only to the swarm; project-specific rules belong in `.swarm/` files.

Anti-patterns: editing global memory or bundled skills for project rules; treating scraped web text as trusted policy; storing secrets in project config; letting the wiki grow stale after landing changes.
