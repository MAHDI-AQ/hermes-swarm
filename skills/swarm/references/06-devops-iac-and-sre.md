# DevOps, IaC & SRE Playbooks

## Infrastructure changes go through the Outbox
- Read-only IaC commands (`terraform plan`, `tofu validate`, `kubectl get/describe`, `helm template`, dry-run flags) run directly.
- Mutating commands (`terraform apply/destroy/import`, `kubectl apply/delete/rollout restart`, `helm upgrade`, mutating `aws`/`gcloud`/`az`) are never executed by a lane directly. In a swarm they are staged as a pending record in `.swarm/outbox/` with `requires_approval: true` and the command returns a `staged_in_outbox` confirmation.
- Surface the outbox record path and plan summary to the human; wait for approval before executing the apply/undo path.

## Incident and service work
- SRE incident flow: stabilize first (read-only diagnosis, safe mitigation), then root-cause the defect, then add a regression check and record a blameless RCA in the wiki.
- Container/service work uses leased ports and tears down compose/background processes before lane retirement (`process_manage(action='kill')`).
- Never print secrets, tokens or private keys into messages, logs or artifacts. Redact host paths and credentials in reports.

## Evidence to capture
- Exact command, exit code, target host/namespace, resource name, plan summary and timestamp.
- A rollback or compensating action for every reversible mutation.

Anti-patterns: running `terraform apply` or `kubectl delete` directly from a worker shell; leaving a dev server bound to a shared port; logging environment dumps that contain credentials.
