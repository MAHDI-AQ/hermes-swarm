# v25 audit kit

This directory is the repeatable production-readiness audit for `hermes-swarm` 25.0.0. It exists so
“is it ready?” is answered by evidence, not by the author’s optimism.

**Status:** `v25.0.0` is an annotated tag at `d13d2d5` (the gate exit `0` described below is what it
was cut on). CI run `48961535052` at that commit is green on all five jobs. No GitHub Release and no
marketplace listing exists — the tag is the artifact. OS-02 remains an accepted P1 exception, not a
PASS, and its manual non-FDA Mac checklist is still owed.

| File | Purpose |
|---|---|
| `question-bank.yaml` | 101 failure-shaped questions across 13 domains, each with severity and a pass oracle |
| `finding.schema.json` | the JSON contract every auditor must satisfy; FAIL requires a reproduction |
| `audit-runbook.md` | auditor roster, subagent prompt, verification pass, fix waves, gate |
| `audit-ledger.md` | human status view and signed-exception register |
| `exceptions.yaml` | machine-readable signed P1 exceptions (`audit_score.py --exceptions`); P0 is never excepted |
| `os02-tcc-exception.md` | the OS-02 exception, its controls and the manual non-FDA Mac checklist |
| `os02-macos-research.md` | input evidence on what a hosted runner can and cannot measure (not a support decision) |
| `plan.md` | the v25 sprint: plugin-only core, separation-of-concerns splits, platform matrix, marketplace checklist |

## Quick start

```bash
# Prove the gate itself can pass and fail.
python scripts/audit_score.py --selftest

# Run the full gate after the auditors write their JSON files.
# --exceptions defaults to docs/v25/exceptions.yaml (signed P1 exceptions only).
python scripts/audit_score.py \
  --findings docs/v25/findings \
  --bank docs/v25/question-bank.yaml \
  --exceptions docs/v25/exceptions.yaml

# Single-domain run (partial; says so).
python scripts/audit_score.py \
  --findings docs/v25/findings/security.json \
  --no-require-coverage
```

Exit codes: `0` gate pass (with `accepted_exceptions=N` when a signed P1 exception applies), `1` unresolved P0/P1 / invalid / coverage gap, `2` measured nothing or an unreadable input (including an exception file that tries to except a P0). An exception never turns a non-PASS row into a PASS.

## How to add a question

A question belongs in the bank only if it names a scenario, a failure mode, and an observable oracle.
Add it with a new ID in the owning domain, assign P0–P3, and add it to the ledger owner’s pack. If it
came from an incident, add the regression test in the same change. Never edit a question to make a
past answer pass; add a new question instead.
