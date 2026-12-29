# Incident Triage Blueprint

Use this blueprint for diagnosing production faults, collecting evidence in parallel, and staging safe remediation actions.

## Recommended Posture

- `posture`: `strict`
- `pattern`: `pipeline` or parallel read-only investigators -> remediation packet

## Execution Flow

1. Launch read-only diagnostic packets with empty `owned_paths` to inspect logs, metrics, recent commits, and dependency health in parallel.
2. Stage any external or mutating actions (restarts, deploys, config updates, ticket posts) via `outbox_actions` in `swarm_submit` rather than executing them unreviewed.
3. Operator reviews pending items in the Desktop Cockpit Action Outbox or via `swarm_control(action="approve_outbox" | "dismiss_outbox")`.
4. Record dead ends immediately when a hypothesis is disproved so subsequent packets do not repeat failed investigations.
