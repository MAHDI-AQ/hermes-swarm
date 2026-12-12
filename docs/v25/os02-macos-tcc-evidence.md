# OS-02 — macOS TCC probe: what is measured, what is not, and how to close it

Status: **probe added; verdict unchanged.** This page records the oracle that now ships with the
suite, the exact limitation of a GitHub-hosted `macos-latest` runner, and the two ways OS-02 can be
closed. `docs/v25/findings/final-os7.json` is deliberately untouched — the re-audit decides the row.

- Branch: `v25-production-readiness` at `c4e7adb`
- Test module: `packages/plugin/tests/test_v25_macos_tcc_paths.py`
- APFS half (already on CI): `packages/plugin/tests/test_v25_claim_case_folding.py`,
  `test_real_macos_volume_is_probed`

## Why the probe looks like this

macOS does not refuse a TCC-protected path the way a `chmod` denies one. `os.stat` still succeeds —
the directory looks present and healthy — while the first content access (`open`, `listdir`,
`copytree`) fails with `EPERM`, "Operation not permitted". Two failure modes follow and both are
worth a test:

| failure mode | what it looks like | what the probe asserts |
|---|---|---|
| silent false green | a path check that only stats reports a healthy home/worktree; the refusal surfaces later as a failed copy or a bare traceback | `os.stat` resolves **and** the content read raises `PermissionError` (`test_macos_denial_is_at_the_content_layer_not_metadata`) |
| untyped crash | the `PermissionError` escapes as a traceback instead of a refusal an operator can act on | `PermissionError` with `EPERM`/`EACCES`, never `FileNotFoundError`; the installer's envelope is `HOME_NOT_WRITABLE` + `fix:` and no traceback |

The `EPERM`/`EACCES` split is the honest part of the classification:

- `EPERM` is the signature of an OS-enforced refusal the mode bits do not explain — TCC, SIP or the
  app sandbox. Userspace cannot tell those three apart.
- `EACCES` is an ordinary mode-bit denial (for example `/Library/Application Support/com.apple.TCC/TCC.db`,
  root-owned `0600`). It proves the refusal *shape*, not TCC.

`test_macos_exposes_a_tcc_signature_denial` is therefore the TCC oracle: it requires at least one
`EPERM` refusal. If the runner only offers `EACCES`, it skips with that sentence instead of scoring
TCC as measured.

The probe never writes: it `stat`s, lists, and reads one byte. Candidates, strongest first:

```
~/Library/Application Support/com.apple.TCC/TCC.db
~/Library/Application Support/com.apple.TCC
~/Library/Safari   ~/Library/Messages   ~/Library/Mail
~/Documents   ~/Desktop   ~/Downloads
/Library/Application Support/com.apple.TCC/TCC.db
/Library/Application Support/com.apple.TCC
```

## The runner limitation (exact)

A GitHub-hosted `macos-latest` job runs as the non-GUI `runner` user under a LaunchDaemon, not under
a GUI app that holds a TCC grant. Whether a given protected path is refused then depends on the
image's shipped TCC database and on whether the image pre-granted Full Disk Access to the runner.
Neither is something this repository can control, and the test cannot manufacture a denial
(`tccutil reset` / editing `TCC.db` needs the very permission the probe is testing for, and mutating
the runner's privacy database would be faking the evidence).

So the module **discovers**, then decides:

- a denial exists → the six darwin tests assert the typed/fail-closed shape and pass;
- no denial exists (all candidates readable or absent) → every darwin test **skips** with
  `no TCC- or POSIX-denied path is visible to this process …` plus the per-candidate
  classification. A skip is not a pass and must not be counted as one.

One `UserWarning` per run repeats the classification in the pytest log, so it lands in the uploaded
`pytest.txt` artifact even when the module skips:

```
OS-02 TCC probe on darwin: <no candidate refuses this process | EPERM denial present … | POSIX mode (EACCES) denials only …>. ~/…=readable, …
```

## What a macOS CI run must show

1. `pytest packages/plugin/tests/test_v25_macos_tcc_paths.py -q -rs` on the macOS job, and in
   `pytest.txt`:
   - **closing evidence:** no `SKIPPED` line for the six darwin tests, and the warnings summary
     reads `EPERM denial present (TCC/SIP-class, not explained by mode bits)`;
   - **limitation evidence:** `SKIPPED … no TCC- or POSIX-denied path is visible …` (or
     `… POSIX mode (EACCES) denials only …`) — OS-02 stays unmeasured, the row must not become PASS.
2. The macOS skipped count in the receipt moves by the number of darwin tests that ran here
   (today: six tests in this module; on a non-macOS host all six are skipped).
3. `test_ci_keeps_a_macos_runner_and_runs_this_suite` stays green — without the matrix entry the
   probe can never execute and every skip would be vacuous.

## Local run (this Windows host, expected skips)

```
python -m pytest packages/plugin/tests/test_v25_macos_tcc_paths.py -q -rs
2 passed, 6 skipped
SKIPPED [6] … macOS TCC/sandbox enforcement can only be measured on a macOS host
```

The two tests that pass everywhere are `test_probe_classifier_is_not_a_false_green` (the
`EPERM`/`EACCES`/`absent`/`readable` classifier) and the CI-matrix guard. Five of the six darwin
bodies were also driven on this host against fabricated `Access` rows: they pass on a well-formed
`EPERM` read-denial and fail on a denial that is not a `PermissionError`; they skip (never pass)
when the scan reports no denial. `test_installer_preflight_refuses_a_denied_home` cannot be driven
that way (it needs a real `os.access` refusal) and is covered only by its macOS skip here. That
proves the assertions can fire; it does **not** prove macOS denies.

## Honest residual

Even with the probe green, no runtime code names TCC or the System Settings pane that fixes it. The
refusal is typed and actionable (`install: FAILED [HOME_NOT_WRITABLE]` + `fix:`), but an operator on
macOS sees "permission denied", not "grant Full Disk Access to Hermes". Naming TCC would be a
runtime change to `scripts/install.py` / `path_utils.py`; it is out of scope for this test-only pass
and stays a documented residual.

## Two valid ways to close OS-02

**A. macOS TCC fixture (preferred).** Run this module on a macOS host where a non-GUI probe process
genuinely lacks Full Disk Access — a self-hosted runner started as a LaunchAgent, or a dedicated
non-FDA user in a Tart/Anka VM — then record the run where `test_macos_exposes_a_tcc_signature_denial`
executes instead of skipping, together with the `EPERM` classification line from `pytest.txt`. The
oracle already exists; only the environment is missing.

**B. Signed P1 exception.** Accept OS-02 with the residual named: APFS case-collision measured on
`macos-latest`; TCC refusal measured only as a typed-envelope contract (real `errno` → production
mapping) and simulated denials, with no live `EPERM` observation. The exception needs an owner, an
expiry, and the same two failure modes listed above as the accepted risk.

Anything else — a mocked `PermissionError` presented as TCC evidence, or a green macOS job whose
skips are read as passes — is a false green.
