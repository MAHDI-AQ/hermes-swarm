# Release gate

The gate is deliberately refusing. It reads the final per-domain packages, not the whole historical
`findings/` directory (which still contains superseded FAIL artifacts and reverify reports), plus the
signed-exception register.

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
  --bank docs/v25/question-bank.yaml \
  --exceptions docs/v25/exceptions.yaml
```

`--exceptions` defaults to `docs/v25/exceptions.yaml`, so the last line is the default and not a
hidden switch. A file passed explicitly that does not exist is a refusal (exit `2`), never a quiet
pass.

## Result after the OS-02 exception

```
records=101 passed=99 unresolved=2 blockers=0 accepted_exceptions=1
questions=101 coverage_enforced=True
verdicts: FAIL=1, PASS=99, UNVERIFIED=1
...
ACCEPTED EXCEPTIONS (1, signed P1, non-blocking)
  [P1] OS-02 UNVERIFIED: APFS case-collision and TCC probes remain unmeasured; the declared macOS CI job asserts no macOS-specific oracle — owner repository owner, expires 2027-03-12

RESULT: PASS (1 accepted P1 exception)
```

Exit `0`.

`unresolved=2` is the honest count: `OS-02` is still `UNVERIFIED` and `ARCH-08` is still `FAIL`. The
gate is green because **both** unresolved rows are non-blocking:

| Question | Effective severity | Finding | Gate effect |
|---|---|---|---|
| OS-02 | **P1** UNVERIFIED | APFS case-collision and TCC-protected paths; the TCC half is unmeasurable on a GitHub-hosted runner | **Accepted P1 exception** (`docs/v25/exceptions.yaml`), signed by the repository owner, expires `2027-03-12` |
| ARCH-08 | P2 | dead helpers and a no-op compatibility stub with zero call sites | Non-blocking: the gate blocks on P0/P1 only |

The earlier `INS-03` P0 and `INS-06`/`INS-08` P1 blockers are PASS in `final-ins.json`; the gate still
applies the bank severity floor, so any future downgrade is visible.

## What the exception does and does not buy

Read this before quoting the gate as green.

- **It buys time, not a measurement.** `scripts/audit_score.py` only ever moves a non-PASS P1 row out
  of the blocker set. It never rewrites the verdict: `verdicts:` still reports `UNVERIFIED=1`, the row
  is still listed as unresolved, and `docs/v25/audit-ledger.md` still marks OS-02
  `UNVERIFIED` / `ACCEPTED EXCEPTION`. Nothing here says the TCC probe ran.
- **It is scoped to TCC on darwin.** The APFS case-collision half is measured in CI
  (`test_v25_claim_case_folding.py::test_real_macos_volume_is_probed` on the case-insensitive APFS
  boot volume; the case-sensitive branch is contract-tested on every OS). The exception covers the
  TCC clause only.
- **It has an expiry, an owner and compensating controls.** `2027-03-12`, owner `repository owner`,
  controls listed in the YAML and in [`os02-tcc-exception.md`](os02-tcc-exception.md). An expired
  exception stops applying the day after its expiry and OS-02 becomes a blocker again: the row is
  scored at `P1`, so nothing else has to change for that to bite.
- **P0 is never excepted.** A `P0` severity in the exceptions file is a configuration error: the
  scorer refuses (exit `2`). A P1 exception aimed at a row the bank or package scores P0 does not
  apply either, because the gate scores `max(bank.severity, finding.severity)`.
- **Coverage is still enforced.** An exception cannot hide an unanswered question; only the resolved
  blocker moves.

macOS stays a supported platform. What changed is the claim about one probe: TCC-protected paths are
**best effort / known limitation**, not a measured PASS, until the manual checklist in
[`os02-tcc-exception.md`](os02-tcc-exception.md) is run on a Mac whose process was never granted Full
Disk Access.

## What this gate does not cover

- It scores the packages above, not the historical `reverify*.json` evidence. The ledger remains the
  authoritative mapping from question to artifact.
- It does not run the tests. CI run `48940243523` at `66c2e70` is the current 3-OS test/install/doctor
  evidence; local Windows on the same tree was `1057 passed, 11 skipped` (`1068 collected`).
- It does not prove the exception is still warranted. The exception's own controls are the proof
  obligation, and the expiry is the forcing function.
- The live WSL2 lab is evidence for one scenario, not a release gate. Its four P1 usability defects
  are recorded in `docs/v25/live-lab-report.md`.

