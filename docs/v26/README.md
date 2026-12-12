# v26 plan index

Everything here is **planned and gated**: no line of it may be implemented before the `v25.0.0` tag
exists. The horizon order and the one rule live in [`docs/ROADMAP.md`](../ROADMAP.md).

| Doc | What it contains |
|---|---|
| [`AUTONOMIC-SWARM-PLAN.md`](AUTONOMIC-SWARM-PLAN.md) | The full plan: guardrails and invariants, quantitative exit targets, Waves 1–4, planned module map, dependencies, stop conditions, acceptance evidence, change log |
| [`../v25/plan.md`](../v25/plan.md) | The release that must finish first |
| [`../v25/release-gate.md`](../v25/release-gate.md) | The three rows currently holding the tag |

## The waves in one line each

- **Wave 1 (`v25.1`)** — invisible plumbing: path virtualization, implicit human claims, event-driven
  claim waits, auto-oracles and in-submit verification.
- **Wave 2 (`v25.2`)** — cross-session history, dual-database lifecycle sync, host/environment
  resilience.
- **Wave 3 (`v26.0`)** — elastic auto-sizing, autonomic failure reshaping, reversible landing and proof
  capsules.
- **Wave 4 (SwarmBench)** — ten scripted end-to-end scenarios that assert the four programme metrics.

## Read order

1. `docs/ROADMAP.md` — why the order is fixed.
2. This plan's *Guardrails and invariants* — the constraints that outrank any feature.
3. The wave you are about to build, plus its row in *Planned file and module map*.
4. *Stop conditions* and *Acceptance evidence* — what "done" and "halt" mean before you start.
