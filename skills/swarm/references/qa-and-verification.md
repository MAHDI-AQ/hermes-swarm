# QA & Adversarial Verification

## 3-Tier Verification Protocol

1. **Tier 1 — Fast Author Self-Check (per writer):** Run targeted unit/syntax checks on owned files only before `hive_submit(outcome="done")` — do not run full E2E per lane.
2. **Tier 2 — Single Integrated Gate & Bounded Convergence (once per wave/epoch):** After `hive_scope(action="integrate")` (or final synthesis on non-code deliverables), run **one** `verifier` (plus **one** `critic` when `require_visual_qa=true`) using one targeted, representative, non-redundant evidence set across code, UI, API/CLI, or research/docs. FAIL only on blocking/high-severity defects (log minor polish nits in your summary without FAILing). On `FAIL`, warm-reassign only the broken owner (`attempt += 1`), patch only the reported blocking defects, and re-verify the fixed defect + brief smoke check — converge in 1-2 passes.
3. **Tier 3 — Optional Deep Audit:** Spawn `auditor` / `security` only when explicitly requested or high-risk.

## Read-Only QA & Fast-Lane Research

- **SWE QA (`verifier`, `critic`, `auditor`):** Project tree is read-only; run the project's configured test, build, or browser verification suite without writing cache artifacts or temporary outputs into tracked repository directories (write logs and screenshots to your scratch directory).
- **Fast-Lane Research QA:** Bundle URL liveness, citation/date grounding, and formula/table consistency into a **single** `auditor` / `verifier` pass before final polish.

## Visual & Gate Modes (`require_visual_qa`, `qa_gate_mode`)

- **`strict`** (default): Unverified/failing checks block acceptance; visual UI changes require headless browser verification with console/network checks and `process_manage(action="kill")` cleanup.
- **`adaptive` / `advisory`**: Adapts or logs missing-check warnings without hard-blocking `hive_submit` where configured.
- Avoid stale runs (`git_tree_sha` mismatch), test-collection-only checks, `--help` probes, `|| true`, and direct SQLite DB probing.
