# Verification, Rubrics & Document Craft

## Independent verification
- Pick the verification posture that matches risk: `flow_off` for trivial work, structured tests/checks, `executable_oracle` for red-first engineering, and independent rubric review for prose/UI/research.
- A judge must be a non-author. The judge packet carries the candidate tree, diff, oracle command and rubric, and hides maker rationale to prevent anchoring.
- Evidence must be produced by a real run against the candidate tree. Summaries from the builder are not evidence.

## Rubrics and receipts
- Define 3-6 falsifiable rubric criteria with weights before judging. Record verdict, score, failing criteria and exact evidence in `hive_review` / `hive_submit`.
- For prose and research, check citations, `[Estimate / Assumption]` badges, arithmetic consistency and audience fit. A prose math check catches claims whose numbers do not add up.
- For `.xlsx`/`.docx`/`.pptx`, run the stdlib document auditor: broken references, static sum formulas, leftover placeholders, overflowing slides.

## Judge verdicts
- `PASS` requires every must criterion proven (omit `verdict_data.falsifier` on `PASS`); `FAIL` names the exact failed criterion and reproduction command; use `needs_info` when evidence is missing/ambiguous or `blocked` when external approval or environment access prevents verification.
- If tests fail, the builder retries with the judge's reproduction; duplicate failed hypotheses belong in `Ruled-Out Dead Ends`.

Anti-patterns: self-verifying as the builder; accepting "looks good" without a command/file hash; weakening an oracle or test to get green; judging prose without opening the rendered output.
