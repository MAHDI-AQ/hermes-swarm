"""Zero-dependency fallback oracles and the 200 ms toolchain preflight (Wave 1.4).

Wave 1.4 of ``docs/v26/AUTONOMIC-SWARM-PLAN.md``: a worker never burns a turn
discovering that ``playwright`` is missing, or guessing which command counts as
proof. Three modules, deliberately stdlib-only (PyYAML is optional):

``preflight``
    Probes the repo + host once, inside a hard 200 ms cap, and produces a
    manifest of the runners and binaries that actually exist plus the exact
    command line for each. ``_bus.verification`` persists it on the scope row
    (``scopes.oracle_manifest_json``) and renders it into work packets.

``builtins``
    Deterministic validators chosen by touched file extension, so a step with no
    ``evidence_cmd`` and no repo test suite still gets a real check:
    ``.html/.svg`` structure + inline-script + relative assets (+ optional
    headless console pass), ``.py/.js/.mjs`` syntax, ``.json/.yaml/.toml`` strict
    parse, ``.md/.txt`` UTF-8 contract/heading/link checks.

``runner``
    Bounded shell execution for an explicit ``evidence_cmd``. POSIX/Windows-bash
    commands run under ``set -o pipefail`` so ``pytest | tail`` can never mask a
    non-zero exit (the rule ``_bus.verification`` already enforces when it reads
    evidence back); the recorded command string is the command that actually ran.

``glue``
    The SQLite-facing half (manifest persistence, plan selection, evidence
    recording, no-retry fence) that ``_bus.verification`` delegates to, so the bus
    module stays small. The bus facade is passed in rather than imported.

Nothing here raises into a caller: every entry point returns a plain dict and
degrades to ``{"ok": False, ...}`` on an internal error.
"""

from __future__ import annotations

#: Key under which the preflight manifest lives inside
#: ``scopes.oracle_manifest_json`` (an existing dict column owned by the domain
#: packs, so the preflight adds its own key instead of replacing the document).
MANIFEST_KEY = "toolchain"

#: Bumped when the manifest shape changes; readers tolerate older values.
SCHEMA_VERSION = 1

__all__ = ["MANIFEST_KEY", "SCHEMA_VERSION", "preflight", "builtins", "runner", "glue"]
