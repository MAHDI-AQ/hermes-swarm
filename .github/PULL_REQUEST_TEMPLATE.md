# Pull request

Thanks for the change. This template exists so the reviewer does not have to guess what you ran.
Keep it short; delete sections that do not apply.

## What changed and why

<!-- One paragraph. Link the issue or audit finding (for example MKT-04) this addresses. -->

## Scope check

- [ ] The change stays inside the unified plugin root, `desktop-src/`, `desktop/`, `tests/`, `scripts/`, `docs/`, `.github/`, or root policy/docs files.
- [ ] No `hermes-agent` core file and no `antigravity-hermes-bridge` file is modified or imported.
- [ ] Version lockstep passes (`python scripts/bump_version.py --check`); bump at the start of a cycle with `python scripts/bump_version.py --minor|--patch`.
- [ ] If `desktop-src/src/` changed, `node desktop-src/build.mjs` was run and
      `desktop/plugin.js` is in this diff.
- [ ] If a tool, schema, hook, or command changed, `plugin.yaml`, the schema, and the handler agree.
- [ ] No credentials, tokens, private keys, or personal absolute paths were added.

## What I ran

Paste the exact commands and their result lines. Do not write "tests pass" without them.

```text
$ python -m pytest tests -q --tb=short
…

$ python scripts/bump_version.py --check
…

$ node desktop-src/build.mjs
…

$ node desktop-src/tests/surface.test.mjs
…

$ python scripts/dev-link.py --verify
…
```

## Tests for the behavior

<!-- Which test covers this change? A behavior fix or a new behavior needs a new test in
     tests/ (or the desktop harness in desktop-src/tests/). If there is no test, say why here. -->

## Docs

- [ ] A support row this change invalidates was updated in `docs/SUPPORT-MATRIX.md` (counts there are
      dated snapshots cited with a CI run id; add or correct the row rather than a second copy).
- [ ] New behavior is documented, or the absence is intentional and stated here.

## Not verified

<!-- Anything you could not run (another OS, a live swarm, the desktop app, a slower scenario).
     Write it here rather than implying it was covered. "Unverified" is an acceptable answer. -->
