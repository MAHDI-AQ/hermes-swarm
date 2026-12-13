# v27 discovery — universal harness, topology and simplification

> **Status: discovery complete.** The three reports, the merged scorecard and the executive summary below
> are the v27 evidence base. This directory is read-only discovery: it changes no runtime code.

The v25 audit answered *"does it crash, leak, or lie?"*. v27 discovery answers a different
question: *"why is this not yet an effortless, universal harness for any tool, topology, project,
model, and user?"*

## Entry gate

1. `v25.0.0` is tagged and its release gate is green.
2. `v26.0` is closed, with the Wave 1–4 exit targets met or explicitly parked.
3. The discovery run starts from a frozen SHA; no runtime edits are made while it runs.

## What is in this directory

| File | Contents |
|---|---|
| [`00-executive-summary.md`](00-executive-summary.md) | Consultant-facing synthesis: P0/P1 first, domain table, method and limits |
| [`summary-scorecard.json`](summary-scorecard.json) | Merged 120-row scorecard: classification, severity, finding, `file:line`, metric, totals, merge defects |
| [`01-universal-harness-topologies-and-tools.md`](01-universal-harness-topologies-and-tools.md) | TOOL, TOPO, PROJ, MOD |
| [`02-context-prompts-verification-and-friction.md`](02-context-prompts-verification-and-friction.md) | CTX, FRIC, VER, UX |
| [`03-silent-bugs-lifecycle-observability-and-simplification.md`](03-silent-bugs-lifecycle-observability-and-simplification.md) | SILENT, LIFE2, OBS, SIMP |
| [`scorecard-01.json`](scorecard-01.json) · [`scorecard-02.json`](scorecard-02.json) · [`scorecard-03.json`](scorecard-03.json) | Per-report machine-readable rows (40 each) |
| [`QUESTION-BANK.md`](QUESTION-BANK.md) | The full 120-question bank: 12 domains × 10 questions, with the required classification, evidence and severity rules |
| [`README.md`](README.md) | This index, entry/exit gates and deliverables |

## The 12 domains

| Domain | ID prefix | Question |
|---|---|---|
| Tool & harness universality | `TOOL` | Every native Hermes tool, MCP server, skill, vision input and future tool |
| Topology universality | `TOPO` | Solo loop, pair, map-reduce, race, debate, cyclic optimizer, fractal pods |
| Project & domain agnosticism | `PROJ` | Empty folders, monorepos, non-code work, data science, odd paths |
| Context and prompt economics | `CTX` | Cold tokens, KV-cache stability, compaction, prompt contradictions |
| Model diversity | `MOD` | Frontier and local models, 16k–32k context, provider outages, rate limits |
| Silent bugs and half-wiring | `SILENT` | Swallowed exceptions, dead schema, unwired config, false-green features |
| Friction and failure loops | `FRIC` | Cold starts, refusal actionability, retry loops, serialization |
| Lifecycle continuity | `LIFE2` | Multi-day, multi-tab, sleep, prune, move, migrate, reopen |
| Verification depth | `VER` | Which directory is verified, integration testing, anti-gaming, non-code proof |
| Human UX | `UX` | Jargon, first 60 seconds, course correction, undo, CLI parity, RTL |
| Observability truth | `OBS` | Soak, patch convergence, layout, cost accounting, explainability, error boundaries |
| Architectural subtraction | `SIMP` | Largest files, duplicated parsers, dual admission, facade debt, test speed |

## Deliverables

Three reports, one merged 120-row scorecard and one executive summary, written under this directory and
ready for the external Principal Architect:

1. `01-universal-harness-topologies-and-tools.md` — TOOL, TOPO, PROJ, MOD
2. `02-context-prompts-verification-and-friction.md` — CTX, FRIC, VER, UX
3. `03-silent-bugs-lifecycle-observability-and-simplification.md` — SILENT, LIFE2, OBS, SIMP
4. `summary-scorecard.json` — all 120 IDs with classification, severity, `file:line`, one-sentence
   finding, and the measured metric, plus totals and merge defects
5. `00-executive-summary.md` — consultant-facing synthesis: P0/P1 first, domain table, method and limits

Every classification is one of:

- `SOLID` — fully wired, low friction, proven
- `FRICTION` — works, but wastes turns/tokens/latency or leaks jargon
- `HALF_WIRED` — schema/config/code exists, but a reader, writer or UI hook is missing
- `SILENT_BUG` — swallowed exception, wrong assumption, race or logic flaw
- `MISSING` — capability gap blocking universal support

Severity is `P0`–`P3`. Every answer must cite exact `file:line` and, where applicable, a small
read-only probe or measurement. No guesses, no opinions, no runtime edits.

## How this feeds v27

The reports and scorecard go back to the external consultant. They are the evidence base for the
v27 master plan: a ranked silent-bug/friction kill-list, a simplification cut, and a universal
harness sprint plan. The discovery itself does **not** fix anything; fixes belong to the v27 plan.

## Exit gate

- 120/120 questions answered and classified.
- Every answer has `file:line` evidence and a measured metric where the question asks for one.
- The three reports, the merged scorecard and the executive summary exist and are internally consistent.
- The frozen SHA and any unmeasured rows are named explicitly.
- Nothing under `packages/`, `scripts/` or the desktop source was modified.
