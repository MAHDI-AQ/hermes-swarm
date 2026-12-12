# OS-02 — the TCC exception and what closes it

Status: **`UNVERIFIED` / ACCEPTED P1 EXCEPTION**, not PASS. The machine-readable record is
[`exceptions.yaml`](exceptions.yaml); the human register is in
[`audit-ledger.md`](audit-ledger.md) § Signed exceptions. Owner `repository owner`, accepted
`2026-12-12`, expires `2027-03-12`.

| Field | Value |
|---|---|
| Question | OS-02 (P1) — macOS case-insensitive APFS and TCC-protected paths |
| Verdict | `UNVERIFIED` (`final-os7.json` @ `a569ae3`) — the exception does not change it |
| Gate effect | non-blocking while unexpired: `records=101 passed=99 unresolved=2 blockers=0 accepted_exceptions=1`, exit `0` |
| Measured | APFS case-insensitive claim/containment/NFD on the real macOS boot volume, in CI |
| Not measured | a genuine TCC refusal (`stat` OK, read `EPERM`) and the typed envelope it produces |
| Why not measured | the hosted image pre-grants Full Disk Access to `/bin/bash` and the runner agent chain, so no protected path refuses the job |
| Closes on | the checklist below, on a Mac whose process was never granted Full Disk Access |

macOS remains a **supported** platform ([`SUPPORT-MATRIX.md`](../SUPPORT-MATRIX.md)). What is best
effort is one probe: TCC-protected paths. Do not read "macOS supported" as "TCC measured", and do not
read this exception as permission to remove macOS from the matrix.

## Why CI cannot close it

TCC authorises the *responsible process*, not the tool a job runs. The macOS runner image seeds the
system TCC database at build time with `kTCCServiceSystemPolicyAllFiles` for `/bin/bash`,
`/opt/hca/start_hca.sh`, `/usr/local/opt/runner/runprovisioner.sh` and `com.apple.Terminal`
(`actions/runner-images`, `images/macos/scripts/build/configure-tccdb-macos.sh`). Measured
consequence, run `48946794085`: every candidate is `readable`, including
`/Library/Application Support/com.apple.TCC/TCC.db`, and the darwin-only oracle skips with that
per-candidate classification instead of passing quietly.

The details and the rejected levers (`tccutil reset`, editing `TCC.db`, `codesign` entitlements,
`sandbox-exec`, MDM PPPC, `sudo -u`) are in [`os02-macos-research.md`](os02-macos-research.md). That
memo is **input evidence** for this exception, not a decision to drop macOS.

## Compensating controls in force

1. **APFS CI probe.** `packages/plugin/tests/test_v25_claim_case_folding.py::test_real_macos_volume_is_probed`
   runs on the macOS CI runner and measures the folding branch against the real case-insensitive APFS
   boot volume; the case-sensitive branch stays pinned by the explicit
   `set_case_insensitivity_override(False)` contract test on every OS. APFS is not part of the
   exception.
2. **Typed TCC fail-closed tests.** `packages/plugin/tests/test_v25_macos_tcc_paths.py` keeps the
   classifier, the `EPERM`/`EACCES`/absent/`readable` envelope mapping and the installer
   `HOME_NOT_WRITABLE` refusal pinned on every OS; the darwin-only oracle may skip, but only with a
   reason that names what it saw.
3. **Manual run on a non-FDA Mac before the next release** — the checklist below.
4. **Support matrix marks TCC best-effort / known limitation** while keeping macOS supported, so no
   operator reads a hosted-runner result as a TCC proof.

## Manual checklist — a non-FDA Mac

Preconditions, all required. If any is false the run is not evidence:

- [ ] A Mac (bare metal or VM) where the account you use has **never** been granted Full Disk Access.
- [ ] You are not running under `sudo`, and the terminal/IDE you use has **not** been granted FDA
      (check System Settings → Privacy & Security → Full Disk Access; Hermes, Terminal and iTerm must
      be absent or off).
- [ ] You write down the macOS version and whether FDA was ever granted to the shell or IDE.
- [ ] You use a checkout of this repository at the release SHA, with the test dependencies installed
      (`pytest pyyaml fastapi httpx ruamel.yaml jsonschema`).

Steps:

1. Classify the process before running anything:

   ```bash
   python3 - <<'PY'
   import errno, os
   p = os.path.expanduser("~/Library/Application Support/com.apple.TCC/TCC.db")
   try:
       st = os.stat(p); print("stat ok, size", st.st_size)
   except OSError as e:
       print("stat", errno.errorcode.get(e.errno), e.strerror)
   try:
       open(p, "rb").read(1); print("read ok -> this process has FDA; NOT an oracle")
   except OSError as e:
       print("read", errno.errorcode.get(e.errno), e.strerror)   # want EPERM
   PY
   ```

   Want: `stat ok` **and** `read EPERM`. If the first access raises a TCC prompt, click **Don't
   Allow** once — that writes a persistent deny row for your own machine and is a user decision, not
   manufactured evidence. If you see `read ok`, stop: this host cannot close OS-02.

2. Run the oracle:

   ```bash
   python -m pytest packages/plugin/tests/test_v25_macos_tcc_paths.py -q -rs
   ```

3. Record the evidence in the finding and the ledger:

   - the host (macOS version, Apple silicon/Intel, FDA-never-granted statement),
   - the exact command and the git SHA,
   - the pytest summary and the warnings block, in full.

Closing evidence is **both**:

- no `SKIPPED` line for the six darwin tests, and
- a warnings summary reading
  `EPERM denial present (TCC/SIP-class, not explained by mode bits)`.

A run that reports only `POSIX mode (EACCES) denials only` is a partial close: it proves the typed
refusal, not the TCC class. Say so; do not round it up.

## After the run

| Result | Action |
|---|---|
| Full close (EPERM at the content layer) | Re-issue `final-os7.json` OS-02 as `PASS` citing the host run, then **delete** the OS-02 entry from `exceptions.yaml` (leave `exceptions: []`) and re-run the gate; `accepted_exceptions` must drop to `0`. |
| Partial (POSIX-mode denials only) | Keep the exception, record the partial close in the finding and this file, and re-audit at the next release. |
| Not run before `2027-03-12` | Do nothing quietly. The scorer stops applying the exception the day after expiry and OS-02 is a blocker again (exit `1`). Extending it needs a **new** signed entry with a new reason, owner and expiry — never an edited date on the old one. |

## What this exception may not claim

- That a mock `PermissionError`, a `chmod 000` directory, a `sudo -u` shell, a `sandbox-exec`
  profile, or an edited `TCC.db` is TCC evidence. A mock is not a runtime; a green suite is not a PASS
  for a question it does not exercise.
- That `macos-latest` provides a TCC oracle. It provides the opposite: a documented, measured FDA
  grant.
- That macOS support is withdrawn. It is not; only the TCC claim is downgraded to best effort.
