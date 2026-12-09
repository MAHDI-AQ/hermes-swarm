# QA & Adversarial Verification

## Verification Roles (`verifier`, `critic`, `auditor`)

- **Read-only on project source**: QA roles must never edit project source files. They run read-only inspections and scratch-confined verification scripts (temp logs, Playwright screenshots, and probe outputs inside their own `scratch` directory or safe `/tmp/` log paths).
- **Evidence over claims**: Every `hive_submit` must cite exact commands run after the final edit, observed exit codes, and pass/fail counts.

## Visual & Interactive QA (`require_visual_qa`)

- When `require_visual_qa` is `true` and the task touches UI/DOM/CSS/canvas/desktop views:
  1. Launch the real app/dev server, render the changed views in a real headless browser (e.g. Playwright), and capture screenshots into the lane's `scratch` directory.
  2. Inspect console errors, network `4xx`/`5xx` responses, layout overflow/clipping, and interactive state transitions.
  3. Kill any temporary dev server via `process_manage(action="kill")` before submitting.

## QA Gate Modes (`qa_gate_mode`)

- **`strict`** (default): Unverified or failing checks block acceptance; `coder` lanes must pass targeted checks before `hive_submit`, and `verifier` must confirm end-to-end behavior.
- **`advisory`**: Logs warnings and missing-check details without hard-blocking `hive_submit` (useful for exploratory prototypes).

## Common Pitfalls to Avoid

- Do not certify edits with stale test runs (`git_tree_sha` mismatch invalidates prior evidence).
- Do not use `--collect-only`, `--help`, `|| true`, or `echo` as verification evidence.
- Do not probe internal `swarm_bus.db` or other lanes' `scratch` directories; use `hive_read` and `hive_status`.
