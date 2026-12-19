# Version Map — legacy tags to pre-1.0 semver

hermes-swarm uses pre-1.0 semver `0.<minor>.<patch>` permanently. Legacy tags from earlier
release numbering are **not separate releases**: each old tag is an alias for the same commit as its
new tag. The new tag replaces the old one going forward; use the new tag in docs, release notes,
and automation.

## Legacy-to-new aliases

| Legacy tag | New tag | Commit |
|---|---|---|
| `v6.0.0-pre-v7` | `v0.6.0-pre-v7` | same commit |
| `v16.0.0` | `v0.16.0` | same commit |
| `v17.0.0` | `v0.17.0` | same commit |
| `v18.0.0` | `v0.18.0` | same commit |
| `v19.0.0` | `v0.19.0` | same commit |
| `v20.0.0` | `v0.20.0` | same commit |
| `v20.0.1` | `v0.20.1` | same commit |
| `v21.0.0` | `v0.21.0` | same commit |
| `v25.0.0` | `v0.25.0` | same commit |
| `v26.0.0` | `v0.26.0` | same commit |
| `v27.0.0` | `v0.27.0` | same commit |

## Next release

- `v0.29.0` is released: annotated tag `v0.29.0` on release commit R1
  `6cb41cf2f1356a521be162d6aea03ab3675157d8` on `v28-master` (the merge of `release/0.29.0`
  `17d2173`), CI run `50415780589` 8/8 green, version carriers `0.29.0`, published non-draft
  GitHub Release (<https://github.com/MAHDI-AQ/hermes-swarm/releases/tag/v0.29.0>); R2 records
  the tagged receipt and pins the catalog draft to R1. Wave 29.6's
  generalization benchmark is **WAIVED (not passed)** — no valid paired evidence; the previous
  release remains `v0.28.0`.
- Patch releases in this line are `0.29.x` (`v0.29.0` -> `v0.29.1`, and so on).

## Rules

- **Trunk is `main`.** Versions are tags, never branches: no version-named trunk branches (`v28-master`, …) or long-lived `release/x.y.z` branches. Branch names in receipts before v0.30 are historical.
- Release tags are `v0.<minor>.<patch>`.
- Use the patch octet for fixes (`0.29.0 -> 0.29.1`); do not bump the middle number on every change.
- Never use a major version `>= 1` and never use legacy `27.0.0` / `28.0.0`-style numbers.
- Update all version carriers in lockstep and bump only when the release wave requires it.
