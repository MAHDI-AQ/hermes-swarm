# Starter `.swarmpack` gallery (12 editable blueprints)

Plain YAML/Markdown blueprints for hermes-swarm. Every `*.swarmpack` file is a portable pack
manifest (`kind: swarmpack`, `schema_version: 1`, `name`, `files`) whose `files` mapping contains
only plain-text Markdown and YAML: `project.yaml`, `PINNED.md`, `roles/*.md`, `workflows/*.yaml`,
`rubrics/*.md` (including `rubrics/anti-slop.md`), `templates/*.md` and `wiki/*.md`.

They carry no personal data, secrets, external links or third-party services, and they pass the
`.swarmpack` ASI04 scanner and leave `.swarm/tools/` empty.

## Use a pack

```bash
/swarm pack import packages/plugin/packs/strict-tdd-engineering.swarmpack
```

The pack is imported into the active workspace's `.swarm/` tree (a project directory, Topic Space,
Named Space or Ghost Mode store). Existing `.swarm/local.yaml` overrides are never overwritten.
Export the customized tree back to a portable pack with:

```bash
/swarm pack export my-team.swarm.yaml
```

Every file is editable: change `project.yaml` (interaction mode, verification posture, routes,
`remote_ssh`), edit a role prompt under `roles/`, or tune a workflow under `workflows/` and it
hot-reloads on the next resolve. Workflows validate through the shared workflow normalizer and load
through the workflow engine after import.

## Gallery

| Pack | Domain pack | Entry workflow | What it does |
|---|---|---|---|
| `ssh-gpu-perf-lab` | `software` | `gpu-benchmark-loop` | Direct-SSH remote devbox with an `iterative_refinement` GPU benchmark loop and Radix prefix-cache telemetry. |
| `strict-tdd-engineering` | `software` | `strict-tdd` | Red-first TDD, test-tamper lock, combined-tree integrate gate, independent verifier and post-verify `@chore` sweep. |
| `sre-incident-warroom` | `ops.sre` | `incident-warroom` | Parallel mitigation and root-cause tracks, Outbox-staged risky changes, recovery verification and a blameless RCA under `wiki/INCIDENTS/`. |
| `council-advisor` | `strategy.product` | `council-panel` | Five orthogonal advisors, blind-first Round 1, two cross-examination rounds and a Protected Minority Dissent box. |
| `delphi-forecaster` | `strategy.product` | `delphi-forecast` | Blind Round-1 quantitative estimates, anonymized Round-2 median/IQR convergence and a verified forecast brief. |
| `academic-lit-review` | `science.lit` | `lit-review` | Map-shard source extraction, verbatim source locker, citation forensics and a grounded review with references. |
| `contract-redliner` | `legal.compliance` | `contract-redline` | Clause risk audit, word-level prose redlines and tracked `<w:ins>`/`<w:del>` `.docx` verification with a counsel-review gate. |
| `bilingual-ar-en-studio` | `l10n.global` | `bilingual-draft` | Paired native Arabic and English drafting locked to `wiki/GLOSSARY.md`, RTL preview and back-translation parity audit. |
| `market-competitor-dossier` | `strategy.product` | `competitor-dossier` | Parallel competitor scouts, recency and contradiction audit, and a self-contained standalone HTML dossier. |
| `spreadsheet-document-studio` | `exec.cos` | `document-studio` | Planner, builder/toolsmith and stdlib `doc_file_auditor` pipeline for `.xlsx`, `.docx` and `.pptx` deliverables. |
| `longform-writers-room` | `creative.studio` | `writers-room` | 3-tier `.swarm/brain/` continuity, voice rubric (`/swarm learn-voice`) and anti-slop chapter verification. |
| `folder-declutterer` | `software` | `folder-declutter` | Content-aware bulk classification, mandatory Dry-Run Preview Table at a human breakpoint, reversible moves and an undo manifest. |

## Pack anatomy

- `project.yaml` - project defaults: `interaction_mode`, `orchestration_mode`, canonical
  `verification_posture` (`executable_oracle`, `fact_source_check`, `dynamic_rubric` or
  `flow_off`), empty `routes`, and `remote_ssh` for the SSH lab pack.
- `PINNED.md` - hard, non-negotiable rules for the pack.
- `roles/*.md` - role prompts with YAML frontmatter (`skeleton`, `display_name`, `domain`,
  `tagline`) binding each persona to one of the five immutable capability skeletons; they double as
  castable personas.
- `workflows/*.yaml` - the entry workflow and any supporting workflow, using canonical roles,
  verified dependencies, `{goal}` objectives and a `requires_verdict` verifier step.
- `rubrics/*.md` - quality/rubric axes; `rubrics/anti-slop.md` adds literal banned phrases that the
  anti-slop scrubber loads on top of its built-in rules.
- `templates/*.md` - fill-in deliverable formats.
- `wiki/*.md` - runbooks, protocols, glossaries and checklists the pack expects the swarm to read.

## Editing and contributing

Keep packs plain text and portable: no executable `tools/`, no `local.yaml`, no secrets or personal
data, no external URLs, and no third-party service dependencies. After editing a pack, run the
gallery tests:

```bash
pytest packages/plugin/tests/test_v28_23a_packs_gallery.py -q
```
