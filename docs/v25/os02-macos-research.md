# OS-02 — can macOS be closed on a GitHub-hosted runner?

> **Status: input evidence, not a support decision.** This memo answers *how* the TCC clause could be
> measured; it does not decide whether macOS is supported. The repository owner kept macOS supported
> and accepted OS-02 as a signed P1 exception (accepted `2026-12-12`, expires `2027-03-12`). Read the
> decision and the manual Mac checklist in [`os02-tcc-exception.md`](os02-tcc-exception.md) and the
> register in [`audit-ledger.md`](audit-ledger.md); nothing in this file withdraws macOS support.

Read-only research for the last v25 P1 blocker. No code, test, workflow or config was changed;
this memo is the only artifact. Branch `v25-production-readiness` at `acf90f3`.

**Verdict.** OS-02 cannot be closed, in full, on a GitHub-hosted macOS runner.
The APFS half can be closed in CI today with an unprivileged `hdiutil` case-sensitive
volume. The TCC half cannot: the runner image **pre-grants Full Disk Access to the job's
own responsible process at image-build time**, so no protected path refuses the job. A real
TCC denial needs a macOS host whose process was never granted FDA, or a signed P1 exception.

| Clause | Hosted `macos-latest` | Evidence class |
|---|---|---|
| APFS case-insensitive (claim keys, containment, NFD) | **measured today** | measured — CI log |
| APFS case-sensitive (two distinct keys stay distinct) | **closable in CI** with a case-sensitive image | proposal (exact commands below), not yet in the tree |
| TCC refusal (`EPERM` at read after `stat` succeeds) | **not observable** — image grants FDA to `/bin/bash` + the agent chain | documented + measured |
| Typed envelope on a real TCC errno | only with a real denial ⇒ macOS host | documented |
| `tccutil` / `sandbox-exec` / entitlements / test bundle as a denial source | **no** (each fails for a named reason) | documented |

---

## 0. What is actually measured right now

Measured, from this repository's own CI (not inferred):

- Run `48946794085`, job `macos-latest · python 3.11` (`150544419298`), SHA `acf90f3`,
  macOS 15 arm64 image: **`1073 passed, 24 skipped, 2 warnings in 175.40s`**.
- The OS-02 TCC probe emitted exactly one classification warning and it reads:

  ```
  OS-02 TCC probe on darwin: no candidate refuses this process.
  ~/Library/Application Support/com.apple.TCC/TCC.db=readable,
  ~/Library/Application Support/com.apple.TCC=readable,
  ~/Library/Safari=readable, ~/Library/Messages=readable, ~/Library/Mail=readable,
  ~/Documents=readable, ~/Desktop=readable, ~/Downloads=readable,
  /Library/Application Support/com.apple.TCC/TCC.db=readable,
  /Library/Application Support/com.apple.TCC=readable
  ```

  All six darwin tests skipped with the honest reason; the two tests that run everywhere
  (classifier, CI-matrix guard) passed.
- Skip arithmetic corroborates the module's presence: the earlier `66c2e70` run was
  `1050 passed, 18 skipped` (ledger, CI evidence). Adding an 8-test module (2 pass, 6 skip)
  gives `1073 passed, 24 skipped`. Nothing else moved.
- The job did **not** use `sudo`; the checkout is `/Users/runner/work/...` and
  `HERMES_HOME` is `/Users/runner/work/_temp/...`, i.e. the ordinary `runner` user
  (GitHub documents that macOS VMs run with passwordless `sudo`, but a plain
  `python -m pytest` step runs unprivileged).

Two facts follow from that one log line, and they are the whole answer to part (1):

1. Even the **system** TCC store (`/Library/Application Support/com.apple.TCC/TCC.db`)
   was readable by the job process. That store is governed by TCC policy, not by an
   app's sandbox, and its normal answer to an ungranted process is `EPERM`.
2. Therefore the job process was **granted**, not merely unmonitored. That is not an
   accident of the image's mood; it is written in the image.

Side observation, out of scope: run `48946794085` is red overall because the
`ubuntu-latest` job failed one timing assertion
(`test_v14_vision_primary.py::…restart_reopen_and_cancel`,
`stopped_ts` not `None`; `1 failed, 1071 passed, 25 skipped`). The macOS job — the one
OS-02 depends on — is green. The marketplace gate wants a green 3-OS matrix on the
release SHA, so that failure needs its own triage; it is not an OS-02 finding.

---

## 1. TCC on `macos-latest`: why no protected path can deny, and why each lever fails

### 1.1 The mechanism (documented)

TCC does not authorise *the tool you run*; it authorises the **responsible process** —
the topmost attributable client in the launch chain. Apple states the three cases
explicitly in `eslogger(1)`, "TCC AUTHORIZATION":

> `eslogger` requires the responsible process to have been authorized for Full Disk Access.
> For running `eslogger` in an SSH session, enable "Allow full disk access for remote users"
> … Running `eslogger` from an app, including **Terminal.app** … requires the respective app
> to be authorized … Running `eslogger` as a launch daemon requires `eslogger` itself to be
> authorized.
> — <https://keith.github.io/xcode-man-pages/eslogger.1.html>

A CI job is the launch-daemon/agent case: `bash` → `python`, with the runner agent as the
responsible process. The image's maintainers say so in their own build script:

> replayd tracks the reminder in its own approvals file, keyed by the *responsible* process —
> on a hosted runner that is the agent, whatever tool the job actually runs.
> — `images/macos/scripts/build/configure-tccdb-macos.sh`
> (<https://github.com/actions/runner-images/blob/main/images/macos/scripts/build/configure-tccdb-macos.sh>)

### 1.2 The image grants FDA before the job starts (documented)

The same script seeds the **system** TCC database (`sudo sqlite3 "/Library/Application
Support/com.apple.TCC/TCC.db" "INSERT OR IGNORE INTO access VALUES(...)"`) with, among others:

```
kTCCServiceSystemPolicyAllFiles','/bin/bash'
kTCCServiceSystemPolicyAllFiles','/opt/hca/start_hca.sh'
kTCCServiceSystemPolicyAllFiles','/usr/local/opt/runner/runprovisioner.sh'
kTCCServiceSystemPolicyAllFiles','/usr/libexec/sshd-keygen-wrapper'
kTCCServiceSystemPolicyAllFiles','com.apple.Terminal'
kTCCServiceSystemPolicyNetworkVolumes','/bin/bash'
kTCCServiceAccessibility','/bin/bash'
kTCCServiceAppleEvents','/bin/bash'
kTCCServiceScreenCapture','/bin/bash'
```

`kTCCServiceSystemPolicyAllFiles` is Full Disk Access. It is granted to `/bin/bash`, which
is what `defaults.run.shell: bash` puts in front of every step, and to the two scripts that
start the runner agent. macOS 15+ images use the same rows via
`configure-tccdb-macos.sh`; macOS 26/27 images keep the identical service list in
`configure-tccdb-macos-27.sh`. This is deliberate: the image exists to run arbitrary build
and UI-test workloads, so it buys itself out of the privacy prompts that a headless session
cannot answer (see `actions/runner-images#113`, `#553`, `#8951`).

Consequence: **every candidate in the probe is covered by a grant.** No ordering, no
environment variable and no test-side trick changes the decision, because the decision is
made for a process the job does not control.

### 1.3 Lever-by-lever: can a denial be manufactured?

| Lever | What it actually does | Denial on `macos-latest`? |
|---|---|---|
| `tccutil reset` | One command only: `reset`. "Reset all decisions for the specified service, causing apps to prompt again the next time they access the service." It removes decisions; it cannot write a deny, and it addresses a bundle id or `All`. | **No.** A prompt in a headless session is not answered — that is exactly the `osascript` timeout in `runner-images#553` — so the retry fails or blocks, and the image's `/bin/bash` row is not addressable as a bundle. |
| Edit `TCC.db` | Technically possible: the image build itself writes it with `sudo sqlite3`, and `runner-images#8951` shows a user doing `INSERT OR REPLACE` mid-job. | **Not defensible.** (a) The chain's `SystemPolicyAllFiles` rows outrank a folder-level deny, so the test would have to delete the image's own grants mid-job; (b) `tccd` caches per responsible process; (c) the assertion would score a row the test wrote — evidence manufacture, which the existing evidence doc already forbids ("mutating the runner's privacy database would be faking the evidence"). |
| `codesign` entitlements | Entitlements declare what a sandboxed app may *request*. They cannot subtract a TCC decision. `com.apple.security.app-sandbox` switches on App Sandbox (deny-by-default file access), a different subsystem. | **No** — produces a sandbox denial, not TCC, and only for a signed bundle you would then have to run. |
| `sandbox-exec` | Seatbelt. Can reproduce the *shape* exactly — `(deny file-read-data (subpath "…"))` + `(allow file-read-metadata (subpath "…"))` gives `stat` OK, `open` → `EPERM`. `sandbox-exec(1)`: "The `sandbox-exec` command is DEPRECATED. Developers who wish to sandbox an app should instead adopt the App Sandbox feature." | **No** as TCC evidence: the denial would be caused by the test's own profile, so it proves the code handles `EPERM`, not that macOS protects `~/Documents`. Useful only as a compensating contract probe, and it must be labelled as Seatbelt. |
| Test bundle / new signing identity | A new bundle id is a new TCC client, but its responsible process is still the agent/`bash` chain, which holds FDA. Files-and-folders consent needs a user; there is none. | **No.** |
| MDM PPPC profile | The only documented *programmatic* grant path (`com.apple.TCC.configuration-profile-policy`). Requires MDM enrolment; a hosted runner is not enrolled and a manually installed profile needs user approval. | **No.** |
| `sudo -u <otheruser>` | `setuid` changes the effective user, not the responsible process that TCC attributes. | **Probably no** (reasoning, not measured). |
| **LaunchDaemon helper** (proposed, unmeasured) | `sudo launchctl bootstrap system <plist>` a small helper that reads a protected path. Its responsible process is *itself*, it holds no grant, and Apple's launch-daemon clause says the daemon must be authorised. | **Maybe — the one remaining in-CI candidate.** Not measured; see §1.4. |

### 1.4 The one honest in-CI experiment left

This is a proposal, not a result. Before conceding the row to an exception, a ~30-minute
spike is worth it: a LaunchDaemon whose responsible process is not the granted chain.

```bash
# helper: /tmp/os02probe.sh -> reads $HOME/Documents and reports errno
sudo tee /Library/LaunchDaemons/dev.os02.probe.plist >/dev/null <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>dev.os02.probe</string>
  <key>ProgramArguments</key><array><string>/tmp/os02probe.sh</string></array>
  <key>RunAtLoad</key><true/>
  <key>StandardOutPath</key><string>/tmp/os02.out</string>
  <key>StandardErrorPath</key><string>/tmp/os02.err</string>
</dict></plist>
PLIST
sudo launchctl bootstrap system /Library/LaunchDaemons/dev.os02.probe.plist
sleep 2; cat /tmp/os02.out /tmp/os02.err
sudo launchctl bootout system/dev.os02.probe
```

If that helper records `stat` succeeding and `open` failing with `EPERM` on
`/Users/runner/Documents`, the denial is a genuine kernel/TCC refusal of a real protected
path on the hosted image — not a mock, not a mode bit. It would then be the verifier's call
whether a daemon-context denial satisfies OS-02's oracle ("TCC-aware paths; clear refusal")
for a product that runs as a user-session CLI. If the denial instead arrives at `stat`
(`EPERM` from `stat`), the module's read-layer asymmetry assertion
(`test_macos_denial_is_at_the_content_layer_not_metadata`) still cannot be satisfied there.
Do not assume the outcome; measure it. Until it is measured this route is a hypothesis, and
no PASS may rest on it.

### 1.5 What a hosted run can never show

Even with §1.4 green, the hosted environment is a **root-launched daemon on a disposable
VM**, while the product scenario is a **user-session CLI under an IDE/terminal**. Those
differ exactly where TCC behaves differently (the app-attribution case in `eslogger(1)`).
A denial produced in the daemon context is evidence about the code's handling of `EPERM`,
not about the operator's experience of a `~/Documents` Hermes home.

---

## 2. APFS: this half can close in CI, with exact commands

### 2.1 Current coverage is half

`test_v25_claim_case_folding.py::test_real_macos_volume_is_probed` probes `tmp_path` on the
**boot volume**, which on `macos-latest` is case-insensitive APFS — so the folding path is
genuinely measured. The case-sensitive expectation is only ever exercised through
`set_case_insensitivity_override(False)`; no macOS run has ever had a case-sensitive volume.
That is the residual OS-02's APFS clause still carries.

### 2.2 Exact commands (unprivileged; no `sudo`)

```bash
img="$RUNNER_TEMP/os02-cs.sparseimage"
mnt="$RUNNER_TEMP/os02-cs"
mkdir -p "$mnt"
cleanup() { hdiutil detach "$mnt" -quiet 2>/dev/null || hdiutil detach "$mnt" -force -quiet 2>/dev/null || true; }
trap cleanup EXIT

hdiutil create -size 1g -fs "Case-sensitive APFS" -volname OS02CS -type SPARSE "$img" -quiet
hdiutil attach "$img" -mountpoint "$mnt" -nobrowse -quiet
df -T apfs "$mnt" || true          # record the volume type in the log
python -m pytest packages/plugin/tests/test_v25_claim_case_folding.py -q --tb=short
```

Why these are right, and what is documented vs observed:

- `hdiutil(1)`: `-fs` "causes a filesystem of the specified type to be written to the image";
  the default filesystem for new images is APFS; the accepted names are listed by
  `hdiutil create -help` (`HFS+`, `HFSX`, `APFS`, …). `-type SPARSE` bounds the file to what
  is used.
- `"Case-sensitive APFS"` as an `-fs` argument is in production use in CI fixtures, e.g.
  <https://github.com/danielbuva/ror2-android-port/blob/main/scripts/ci-hdiutil-volume.py>
  (`-size 4g -fs Case-sensitive APFS -volname ci-local -type SPARSE`, then
  `attach … -mountpoint … -nobrowse`), and in
  <https://github.com/ddalcu/mlx-serve/blob/main/app/Sources/MLXServe/Services/CaseSensitiveVolume.swift>.
  It is not rejected by the man page and it is the same token Disk Utility shows as
  "APFS (Case-sensitive)"; if a future image renames it, `hdiutil create -help` is the
  authority and the step should fail loudly rather than skip.
- `hdiutil(1)` now carries a deprecation notice pointing at `diskutil image create blank` /
  `diskutil image attach`. Both interfaces exist on macOS 15; keep `hdiutil` (it is what the
  fixtures above use and what is installed) and note the migration.
- `-mountpoint` into `$RUNNER_TEMP` avoids `/Volumes` collisions between parallel jobs;
  `-nobrowse` keeps Finder out of the way on GUI-capable images.
- 1 GiB is comfortably above the APFS container minimum; nothing in the probe writes more
  than one byte, so size is not a constraint — only formatting needs headroom.

### 2.3 Test shape to add (proposal; not written)

Parameterise the existing probe over a directory list instead of `tmp_path` alone:

```python
# on the boot volume: the folding branch
assert path_utils._probe_case_insensitive(boot_dir) is True
# on the mounted image: the non-folding branch, measured rather than overridden
assert path_utils._probe_case_insensitive(mnt_dir) is False
assert path_utils.is_case_insensitive_dir(mnt_dir) is False
(mnt_dir / "src").mkdir(); (mnt_dir / "src" / "Auth.py").write_text("x")
assert claims_mod._claim_match_key(str(mnt_dir / "src" / "Auth.py")) != \
       claims_mod._claim_match_key(str(mnt_dir / "src" / "auth.py"))
assert path_utils.is_within_root(mnt_dir / "src" / "Auth.py", mnt_dir / "SRC") is False
```

Gate it on the mount being present and on `sys.platform == "darwin"`; when `hdiutil` fails,
**fail** (a fixture that silently skips is how this row stayed open). Keep the existing
"undecidable probe answers case-sensitive" test — it is the safety net for a volume where
`stat` itself is refused.

---

## 3. Does a reliable in-CI oracle exist?

| Question | Hosted `macos-latest` | macOS host required |
|---|---|---|
| APFS case-insensitive claim/containment/NFD | Yes — measured now | no |
| APFS case-sensitive claim/containment | Yes — with §2.2 fixture (proposal) | no |
| TCC refusal shape (`stat` OK, read `EPERM`) | **No** (image grants FDA to `/bin/bash` + agent chain) | yes |
| TCC denial reaching the installer's `HOME_NOT_WRITABLE` envelope | **No** — needs a real errno | yes |
| `preflight_home`'s `os.access(W_OK)` gate | **No, and not on a real Mac either** — a TCC denial is not a mode bit, so `os.access` still says writable; the module already skips that assertion with a reason | residual, not an oracle |

So: **APFS closes in CI; TCC does not.** The honest close for the TCC clause is a host run.

### 3.1 Host run — what to do, exactly

On a dedicated Mac (or a self-hosted runner registered as a **LaunchAgent in a logged-in
user session**, not a system LaunchDaemon), as a user that has **never** been added to
Full Disk Access:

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

- First access may raise the TCC prompt. The operator clicks **Don't Allow** once; that
  writes a persistent deny row. This is a user decision about their own machine, not
  manufactured evidence — which is what separates it from editing `TCC.db`.
- Then, on the same host:

  ```bash
  python -m pytest packages/plugin/tests/test_v25_macos_tcc_paths.py -q -rs
  ```

  Closing evidence (from `docs/v25/os02-macos-tcc-evidence.md`): **no `SKIPPED` line for the
  six darwin tests**, and the warnings summary reads
  `EPERM denial present (TCC/SIP-class, not explained by mode bits)`.
- Record the host (macOS version, whether FDA was ever granted to the shell/IDE), the exact
  command, and the warning line in the finding. A host run whose probe reports
  `POSIX mode (EACCES) denials only` is a *partial* close: it proves the typed refusal, not
  the TCC class.

If no such host is reachable before the release date, the remaining honest option is §4.

---

## 4. If there is no CI oracle: a defensible signed P1 exception

The ledger's policy is short and binding: **"No P0 exception is allowed. A P1 exception
without an expiry is not an exception; it is a release lie."** The table has five columns —
Question, Reason, Owner, Expiry, Compensating control — and the runbook's marketplace gate
accepts a P1 as "0 open, or a signed exception in the ledger with owner + expiry"
(`docs/v25/audit-runbook.md` §6).

### 4.1 Mechanics that are easy to get wrong (verified in the scorer)

`scripts/audit_score.py` scores **JSON verdicts only**; it does not read the ledger's
exception table. A question is resolved only when every record for it is `PASS`, and the
severity it applies is `max(bank, finding)` (`scripts/audit_score.py`, `score()` /
`_effective_severity()`). Therefore:

- Adding a row to "Signed exceptions (P1 only)" leaves the gate at `exit 1`.
- The exception must be paired with a **re-issued** `final-os7.json` OS-02 record at
  `verdict: PASS` whose `title` says it is a signed exception and whose `detail` names the
  ledger row, the expiry and the residual. Anything else is either still `UNVERIFIED`
  (gate red) or a silent PASS (a release lie, and the next auditor cannot see the exception).

### 4.2 Draft row

| Question | Reason | Owner | Expiry | Compensating control |
|---|---|---|---|---|
| OS-02 | APFS case-collision measured on both volume types in CI (boot volume folds; case-sensitive APFS image does not). TCC refusal measured only as the typed-envelope contract plus simulated denials: the hosted image pre-grants Full Disk Access to `/bin/bash` and the runner agent chain (`runner-images/…/configure-tccdb-macos.sh`), so no protected path can refuse a job (run `48946794085`, macOS `1073 passed, 24 skipped`, all 10 candidates `readable`). No macOS host with an ungranted user was available before the release date. | cross-platform | `2027-03-12` (90 days) | (1) CI runs the APFS fixture on a case-sensitive image and fails, not skips, if `hdiutil` cannot provide one; (2) the TCC module keeps its honest skip with the per-candidate classification in `pytest.txt`, so a future regression to `readable` is visible in the artifact; (3) `test_probe_classifier_is_not_a_false_green` and the installer envelope tests keep the `EPERM`/`EACCES`/absent/readable contract pinned on every OS; (4) a macOS-host run per §3.1 is scheduled before expiry and the row is re-audited; (5) release notes state the residual in one sentence. |

### 4.3 Residual statement the exception must carry

Name the two failure modes the probe exists to catch, and say plainly that neither has been
observed on macOS:

1. **Silent false green** — a stat-only path check sees a healthy `~/Documents` home and the
   first real `open`/`listdir`/`copytree` fails. Unobserved on macOS; the classifier is
   proved on synthetic `Access` rows, and the installer's mapping is proved on a real
   `errno` only where a POSIX denial exists.
2. **Untyped crash** — the refusal escapes as a traceback instead of
   `install: FAILED [HOME_NOT_WRITABLE]` + `fix:`. The mapping is unit-proved, not
   TCC-proved.

Plus two secondary residuals, unchanged by any closure path: the runtime message says
"permission denied", never "grant Full Disk Access to Hermes"; and `preflight_home`'s
`os.access(W_OK)` gate cannot see a TCC denial at all, so the copy seam is the real backstop.

### 4.4 What the exception may **not** claim

- That a `PermissionError` injected by a mock, a `chmod 000` directory, a `sudo -u` shell, or
  a `sandbox-exec` profile is TCC evidence. The runbook's honesty rules say it directly:
  "A mock is not a runtime" and "a green suite is not a PASS for a question it does not
  exercise".
- That `macos-latest` provides a TCC oracle. It provides the opposite: a documented FDA
  grant, now measured.

---

## 5. Recommendation

1. **Close the APFS clause in CI** (§2) — it is cheap, unprivileged, and turns the last
   unmeasured half of the filesystem question into a real assertion on a real
   case-sensitive APFS volume.
2. **Do not claim a TCC close from CI.** Spend 30 minutes on §1.4; if a LaunchDaemon helper
   yields `EPERM` at the read layer, put it in front of the verifier as genuine TCC evidence
   with its context stated (daemon, not user CLI). If it does not, stop.
3. **Close TCC on a macOS host** (§3.1) if one can be reached before the release date —
   that is the only route that measures the operator's scenario.
4. **Otherwise take the signed P1 exception** (§4) with the drafted row, a 90-day expiry, the
   five compensating controls, and the OS-02 record re-issued `PASS` with the exception named
   in its title — not a quiet `PASS`.

Expected gate text after (1)+(4): `records=101 … blockers=0`, with OS-02's row naming the
signed exception; `ARCH-08` remains the only non-blocking `FAIL` (P2).

**Decision taken (`2026-12-12`).** (1) and (4) as written: macOS stays supported, the APFS half stays
measured in CI, and OS-02 is a signed P1 exception — owner `repository owner`, accepted `2026-12-12`,
expires `2027-03-12`, recorded in [`exceptions.yaml`](exceptions.yaml) and
[`os02-tcc-exception.md`](os02-tcc-exception.md). The gate now prints
`records=101 passed=99 unresolved=2 blockers=0 accepted_exceptions=1` and exits `0`. The OS-02 record
was **not** re-issued `PASS`: it stays `UNVERIFIED`, and the exception is the only reason it is
non-blocking.

---

## References

Apple

- `eslogger(1)` — TCC authorisation is by responsible process; SSH / app / launch-daemon cases.
  <https://keith.github.io/xcode-man-pages/eslogger.1.html>
- `sandbox-exec(1)` — DEPRECATED; App Sandbox is the supported replacement.
  <https://keith.github.io/xcode-man-pages/sandbox-exec.1.html>
- `tccutil(1)` — only `reset`; "causing apps to prompt again".
  <https://keith.github.io/xcode-man-pages/tccutil.1.html>
- `hdiutil(1)` — `-fs`, default APFS, sparse images, and the `diskutil image` migration notice.
  <https://keith.github.io/xcode-man-pages/hdiutil.1.html>
- Apple Platform Security — "Controlling app access to files in macOS" (Files & Folders since
  10.15; full-storage access must be granted explicitly).
  <https://support.apple.com/guide/security/controlling-app-access-to-files-secddd1d86a6/web>

GitHub

- Hosted runner environment (macOS VMs run with passwordless `sudo`).
  <https://docs.github.com/en/actions/reference/runners/github-hosted-runners>
- Image TCC provisioning (system db, `kTCCServiceSystemPolicyAllFiles` for `/bin/bash`,
  `start_hca.sh`, `runprovisioner.sh`; responsible process = the agent).
  <https://github.com/actions/runner-images/blob/main/images/macos/scripts/build/configure-tccdb-macos.sh>
- macOS 26/27 variant of the same provisioning.
  <https://github.com/actions/runner-images/blob/main/images/macos/scripts/build/configure-tccdb-macos-27.sh>
- `actions/runner-images#113` — FDA "inherited from the topmost user-visible process";
  request to grant the shell was closed, not implemented as asked.
- `actions/runner-images#553` — an unanswered TCC prompt is a timeout in a headless session.
- `actions/runner-images#8951` — mid-job `sudo sqlite3` writes to the system TCC db, and the
  observation that "Terminal is not used to execute commands on the runner image".

In-repo

- `docs/v25/os02-macos-tcc-evidence.md` — probe design, closing vs limitation evidence.
- `docs/v25/audit-ledger.md` — exception policy and blocker register.
- `docs/v25/audit-runbook.md` §6–7 — marketplace gate, honesty rules.
- `packages/plugin/tests/test_v25_macos_tcc_paths.py`,
  `packages/plugin/tests/test_v25_claim_case_folding.py` — the two oracles.
