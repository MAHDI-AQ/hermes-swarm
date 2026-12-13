# Report 6 — release reconciliation: what changed after reports 4 and 5

**Purpose.** Reports 4 and 5 are **audit snapshots**, not living documents. Report 4 was taken against
`dfa85db`; report 5 was taken against `35d678f` (code identical to `dfa85db`) and recorded the tag as
annotated object `c1901c1` → `dfa85db`. Both were correct when written. Between then and now the release
was cleaned up and the tag was moved, so a small number of their rows are stale.

**This note supersedes only the tag and cleanup references in reports 4 and 5.** Every finding, count,
verdict, gate result, test total and open item in those reports stands unchanged unless it is listed in
§3 below. Where this note and a report disagree about a SHA, a tag target or `notes.md`, this note wins;
everywhere else, the reports win.

**Basis.** The repository at `5e80efb`, `git` history and tags, the GitHub Actions API
(`gh run view 49079378016`), and the run's job logs. Verified 2026-12-13. Documentation-only: no code,
test, configuration or Git state was changed in this pass; the only file written is this note.

---

## 1. What changed after reports 4 and 5

| When | Commit | Change | Effect on the reports |
|---|---|---|---|
| 09:36 +0300 | `35d678f` | v27 discovery bundle packaged (docs only) | Report 5's basis; still frozen at `dfa85db` |
| 09:58 +0300 | `2e697a4` | `notes.md` deleted from the tree; release-status text aligned | Report 5 §6.6 "notes.md remains" and conflict row 11 are **superseded** |
| 09:58 +0300 | `5e80efb` | Release docs corrected across six files | Report 4 C1 and report 5 conflict rows 1, 2, 12 are **superseded** |
| — | CI `49079378016` | Green on all five jobs at `5e80efb` | New evidence; earlier run ids stay valid for their own SHAs |
| — | tag `v26.0.0` | Moved from `dfa85db` to `5e80efb`; annotated object is now `bab8750…` | Every "tag object `c1901c1`" row is **superseded** |

`git diff --name-only dfa85db 5e80efb` returns only `*.md` files and the four `docs/v27-discovery/*.json`
scorecards. **No runtime, test, config or desktop file differs between the audit base and the tagged
commit**, so every code-level measurement in reports 4 and 5 remains true of the tag as it stands today.

---

## 2. Current release state (verified, not quoted)

| Field | Value | How verified |
|---|---|---|
| Tag | annotated `v26.0.0`, object `bab8750408a57c0a77dc912069e4b65074cc42d1` | `git for-each-ref refs/tags` |
| Tag target | **`5e80efb`** — `docs(v26): correct tagged release status` | `git rev-parse v26.0.0^{commit}` |
| CI at the tag | run **`49079378016`**, `headSha 5e80efb…`, `conclusion: success`, five jobs | `gh run view 49079378016 --json headSha,conclusion,jobs` |
| Suite totals | Windows **1330/21**, macOS **1325/26**, Linux **1324/27** | job logs, `[0-9]+ passed` |
| Install / doctor / docs jobs | `success` | same run payload |
| `notes.md` | **absent** from the tagged tree | `git ls-tree -r --name-only v26.0.0 \| grep notes.md` → empty; removed in `2e697a4` |
| GitHub Release | **none** — release list returns `[]` | `gh api repos/MAHDI-AQ/hermes-swarm/releases` |
| Marketplace listing | **none** | repository status text; no listing artefact exists |

### 2.1 Status text now agrees with the repository

The five status blocks that report 5 flagged as saying "not tagged" were corrected in `5e80efb`
(6 files, +103/−69). Current text:

| File | Now says |
|---|---|
| `README.md:14,213-215` | `v26.0.0` is tagged and the tagged tree is CI-green on all five jobs with SwarmBench `15/15`; no GitHub Release, no marketplace listing; the tag is the artifact |
| `docs/SUPPORT-MATRIX.md:6-7,51` | same, in the support row for `26.0.0` |
| `docs/ROADMAP.md:11` | `v26.0` row reads "**tagged** … annotated tag on the release commit … no GitHub Release and no marketplace listing" |
| `CHANGELOG.md` | tag-run evidence added; the `26.0.0` entry no longer says untagged |
| `SECURITY.md:7` | `v26.0.0` listed as the current release; "tag is the only artifact" |
| `docs/v26/AUTONOMIC-SWARM-PLAN.md:3-9` | header no longer says "Wave 3 is next"; states the tree is tagged, CI-green, `15/15`, no open production gaps |

So report 5 §7 conflict rows 1, 2, 12 and report 5 §10 item 5 ("demand a post-tag docs commit") are
**closed**: that commit is `5e80efb`. Report 4 §12 row C1 ("no `v26.0.0` tag exists yet") is closed too.

### 2.2 One residual citation drift

`docs/v27-discovery/*` still describe their frozen revision as "`dfa85db` (tag `v26.0.0`)". That is now
imprecise rather than wrong: the tag points one docs commit ahead of the audit base. Since the delta is
documentation only (§1), the v27 verdicts apply to the tagged tree as-is; treat the v27 line as
"audited `dfa85db`, which is code-identical to tag `v26.0.0` at `5e80efb`".

---

## 3. What did not change

None of the following is affected by the tag move, the docs corrections or the `notes.md` removal.

| Open item | State | Source |
|---|---|---|
| **1,100-line module ceiling** | Still breached. 24 non-test modules under `packages/plugin` exceed 1,100 L; `_hooks/pre_tool.py` **4,132 L**, `_tools/scope_lifecycle.py` **3,316 L**. No remediation plan and no CI check enforces the rule. | `docs/ROADMAP.md` standing constraints; measured at `5e80efb` |
| **v27 open findings** | **2 P0 · 17 P1** (plus 73 P2, 28 P3) — `VER-01` verifier judges the wrong directory, `CTX-05` steers silently dropped, and the wider verification/steering clusters. Unfixed; the discovery bundle only reports. | `docs/v27-discovery/00-executive-summary.md` |
| **No `v25.1` / `v25.2` tags** | Still none, local or remote. Both waves ride inside `v26.0.0`; rollback to them means a commit SHA (`a7df413`, `9e26719`). | tag enumeration |
| **CI gaps** | `browser_verify.mjs` (123 Chromium checks), `check_tool_namespaces.py` and `scripts/audit_score.py` are **not** run by `.github/workflows/ci.yml`. They remain local claims. | `grep` over the workflow files → no matches |
| OS-02 exception | P1, `UNVERIFIED`, signed, expires **2027-03-12**; not re-measured. | `docs/v25/exceptions.yaml` |
| Distribution | Tag-only: no Release, no listing, no store metadata. | §2 |

The last three of these are exactly the rows a reader might hope the cleanup fixed. It did not: `5e80efb`
corrected **prose about the tag**, not the engineering or the evidence surface.

---

## 4. How to read reports 4 and 5 now

1. Read them as dated audit artefacts. Their counts, verdicts and defects are pinned to the SHAs they
   name and were not re-derived here.
2. Replace these specific rows when quoting:
   - report 4 §12 C1, and any sentence pairing `v26.0.0` with tag object `c1901c1` or commit `dfa85db`;
   - report 4 §9.1's "branch has since advanced one docs-only commit (`35d678f`)" — it is now three;
   - report 5 §1 (tag row and object `c1901c1e`), §6.6 (`notes.md` present), §7 rows 1, 2, 11, 12,
     §10 items 5 and 9, §11 row on `notes.md`.
3. Keep every other row. In particular, report 5 §12's verdict — "correctly tagged, credible engineering
   milestone, not yet a trustworthy verification product, sequence `VER-01` and `CTX-05` first" — is
   unchanged and is now supported by a green run at the tag itself.

### Reproduction

```bash
git rev-parse v26.0.0^{commit}                                   # 5e80efb
git for-each-ref refs/tags --format='%(refname:short) %(objectname)' | grep v26
git ls-tree -r --name-only v26.0.0 | grep -c notes.md            # 0
git diff --name-only dfa85db 5e80efb                             # docs only
gh run view 49079378016 --json headSha,conclusion,jobs
gh api repos/MAHDI-AQ/hermes-swarm/releases                      # []
```
