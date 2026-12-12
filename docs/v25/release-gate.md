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
    docs/v25/findings/install-matrix.json \
    docs/v25/findings/final-cold.json \
    docs/v25/findings/final-life.json \
    docs/v25/findings/final-data.json \
  --bank docs/v25/question-bank.yaml
```

## Result after the severity-floor fix

```
records=101 questions=101 passed=96 unresolved=5 blockers=3
verdicts: FAIL=4, PASS=96, UNVERIFIED=1
...
UNRESOLVED P0/P1
  [P0] INS-03 FAIL: Upgrade pruning ... (recorded P3)
  [P1] INS-06 FAIL: Offline install ... (recorded P2)
  [P1] OS-02 UNVERIFIED: APFS case-collision and TCC probes remain unmeasured
RESULT: FAIL
```

The gate exits `1` on **three** rows. The first two are the reason the scorer now applies the bank
severity floor: `INS-03` is a bank **P0** recorded as P3 by its package, and `INS-06` is a bank
**P1** recorded as P2. Neither can be called non-blocking without amending the question bank or a
signed exception.

| Question | Effective severity | Finding |
|---|---|---|
| INS-03 | **P0** (recorded P3) | upgrade pruning drops inline config comments and turns `[]` into `null` |
| INS-06 | **P1** (recorded P2) | missing PyYAML gives a raw `ModuleNotFoundError` in one install path |
| OS-02 | **P1** UNVERIFIED | APFS case-collision and TCC-protected paths remain unmeasured |
| ARCH-08 | P2 | dead helpers and a no-op compatibility stub with zero call sites |
| INS-08 | P2 | installer does not reap a crashed run's `.old-<pid>` sibling |

The gate is **not** claimed green. Publishing `24.0.0`/`25.0.0` before these rows are closed would be a
release lie. The macOS CI job runs the suite and install on `macos-latest`; it does not assert an
APFS case-collision or TCC oracle. A macOS host (or a runner with an APFS image and TCC fixtures) is
required to close OS-02.

## What this gate does not cover

- It scores the packages above, not the historical `reverify*.json` evidence. The ledger remains the
  authoritative mapping from question to artifact.
- It does not run the tests. CI run `48882721600` at `25d931e` is the current 3-OS test/install/doctor
  evidence; local Windows at `a51475f` was `953 passed, 4 skipped` (`957 collected`).
- The live WSL2 lab is evidence for one scenario, not a release gate. Its four P1 usability defects
  are recorded in `docs/v25/live-lab-report.md`.
