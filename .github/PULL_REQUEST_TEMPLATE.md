# Pull request

Thanks for contributing to Hermes Swarm. Keep this summary concise and remove sections that do not apply.

## What changed and why

<!-- Summarize the motivation and linked issue or specification in one short paragraph. -->

## Scope check

- [ ] Changes stay strictly inside the unified plugin root (`__init__.py`, `swarm_*.py`), `dashboard/`, `desktop-src/`, `desktop/plugin.js`, `skills/`, `tests/`, `scripts/`, `docs/`, `.github/`, or root policy/docs files.
- [ ] No `hermes-agent` core file is modified or imported; Python imports stay strictly within the 14 public `hermes_sdk` modules with zero third-party runtime dependencies.
- [ ] Version lockstep passes (`python scripts/bump_version.py --check`); bump only via `python scripts/bump_version.py --patch|--minor|--major`.
- [ ] If `desktop-src/src/` changed, `node desktop-src/build.mjs` was run and `desktop/plugin.js` (`< 150 KB`, importing only `@hermes/plugin-sdk` and `react`) is updated in this diff.
- [ ] If any tool, hook, command, setting, or REST endpoint changed, `plugin.yaml`, runtime handlers, `docs/reference/configuration-and-tools.md`, and `docs/plugin-catalog-hermes-swarm.yaml` agree.
- [ ] No credentials, tokens, private keys, or personal paths were added.

## Verification commands run

Paste the exact commands and result lines you ran locally.

```text
$ pytest tests -q --tb=short
...

$ python scripts/bump_version.py --check
...

$ python scripts/verify_doc_truth.py
...

$ node desktop-src/build.mjs && git diff --exit-code -- desktop/plugin.js
...

$ node desktop-src/surface.test.mjs
...

$ hermes plugins validate . --require-sdk --install-deps
...

$ hermes plugins doctor . --ci
...
```

## Tests for the behavior

<!-- Name the tests covering this change in `tests/` or `desktop-src/surface.test.mjs`. If no new test was needed, explain why. -->

## Documentation

- [ ] Updated `docs/architecture/overview.md`, `docs/reference/configuration-and-tools.md`, `docs/plugin-catalog-hermes-swarm.yaml`, or guides if user-facing behavior changed.
- [ ] `python scripts/verify_doc_truth.py` exits `0` (zero broken links, zero horizontal rules, zero leaks).

## Not verified

<!-- Note anything not exercised locally (for example another OS or live desktop app check). -->
