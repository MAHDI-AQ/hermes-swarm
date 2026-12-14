# Version Map — legacy labels to pre-1.0 semver

hermes-swarm uses pre-1.0 semver `0.<minor>.<patch>` permanently. Older documents and release
artifacts used legacy major-version labels for the same releases; they are **not separate
releases**. Each legacy label in the table below names the same release commit as its canonical
pre-1.0 tag. Use the pre-1.0 tag in docs, release notes, and automation.

## Legacy-label to canonical-tag aliases

| Legacy label | Canonical tag |
|---|---|
| `v6.0.0-pre-v7` | `v0.6.0-pre-v7` |
| `v16.0.0` | `v0.16.0` |
| `v17.0.0` | `v0.17.0` |
| `v18.0.0` | `v0.18.0` |
| `v19.0.0` | `v0.19.0` |
| `v20.0.0` | `v0.20.0` |
| `v20.0.1` | `v0.20.1` |
| `v21.0.0` | `v0.21.0` |
| `v25.0.0` | `v0.25.0` |
| `v26.0.0` | `v0.26.0` |
| `v27.0.0` | `v0.27.0` |

## Next release

- `v0.28.0` is the next release.
- Patch releases in this line are `0.28.x` (`v0.28.0` -> `v0.28.1`, and so on).

## Rules

- Release tags are `v0.<minor>.<patch>`.
- Use the patch octet for fixes (`0.28.0 -> 0.28.1`); do not bump the middle number on every change.
- Never use a major version `>= 1` and never use legacy `27.0.0` / `28.0.0`-style numbers in public
  release labels.
- Update all version carriers in lockstep and bump only when the release wave requires it.
