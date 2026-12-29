# Research Synthesis Blueprint

Use this blueprint for parallel literature review, technical investigation, and comparative analysis across independent sources.

## Recommended Posture

- `posture`: `standard`
- `pattern`: `custom` (Wave 0 gather -> Wave 1 synthesize)

## Execution Flow

1. **Wave 0 — Independent Investigation Packets**
   - Assign each researcher one distinct question, source set, or subsystem slice with a disjoint report path.
   - Spill detailed findings to `.swarm/artifacts/<run_id>/<worker_id>.md` and yield `<= 600` token summaries.
2. **Wave 1 — Cross-Check & Synthesis (`depends_on` all Wave 0 packets)**
   - Read the bounded upstream digests automatically injected by `swarm_dispatch`, reconcile contradictions, and produce the unified brief.
3. Track open questions as `requirements` in `swarm_plan` and link follow-up rounds with `parent_run_id`.
