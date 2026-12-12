# Release gate

The gate is deliberately refusing. It reads the final per-domain packages, not the whole historical
`findings/` directory (which still contains superseded FAIL artifacts and reverify reports).

## Command

```bash
python scripts/audit_score.py \
  --findings \
    docs/v25/findings/final-sec.json \
    docs/v25/findings/final-scale.json \
    docs/v25/findings/final-git5.json \
    docs/v25/findings/final-api2.json \
    docs/v25/findings/final-ui.json \
    docs/v25/findings/final-os7.json \
    docs/v25/findings/final-mkt7.json \
    docs/v25/findings/final-ops.json \
    docs/v25/findings/final-arch.json \
    docs/v25/findings/final-ins.json \
    docs/v25/findings/final-cold.json \
    docs/v25/findings/final-life.json \
    docs/v25/findings/final-data.json \
  --bank docs/v25/question-bank.yaml
```

## Result after the severity-floor and installer fixes

```
records=101 questions=101 passed=99 unresolved=2 blockers=1
verdicts: FAIL=1, PASS=99, UNVERIFIED=1
...
UNRESOLVED P0/P1
  [P1] OS-02 UNVERIFIED: APFS case-collision and TCC probes remain unmeasured
RESULT: FAIL
```

The gate exits `1` on **one** row: `OS-02` (macOS APFS case-collision and TCC-protected paths). The
earlier `INS-03` P0 and `INS-06`/`INS-08` P1 blockers are now PASS in `final-ins.json`; the gate still
applies the bank severity floor, so any future downgrade is visible. The one non-blocking FAIL is
`ARCH-08` (P2).

| Question | Effective severity | Finding |
|---|---|---|
| OS-02 | **P1** UNVERIFIED | APFS case-collision and TCC-protected paths remain unmeasured |
| ARCH-08 | P2 | dead helpers and a no-op compatibility stub with zero call sites |

The gate is **not** claimed green. Publishing `24.0.0`/`25.0.0` before OS-02 is measured would be a
release lie. The macOS CI job runs the suite and install on `macos-latest`; it does not assert a real
TCC oracle. A macOS host (or a runner with APFS/TCC fixtures) is required to close OS-02.

## What this gate does not cover

- It scores the packages above, not the historical `reverify*.json` evidence. The ledger remains the
  authoritative mapping from question to artifact.
- It does not run the tests. CI run `48940243523` at `66c2e70` is the current 3-OS test/install/doctor
  evidence; local Windows on the same tree was `1057 passed, 11 skipped` (`1068 collected`).
- The live WSL2 lab is evidence for one scenario, not a release gate. Its four P1 usability defects
  are recorded in `docs/v25/live-lab-report.md`.
