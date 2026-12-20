#!/usr/bin/env python3
"""Prove two installed Hermes plugins do not register the same tool name.

The swarm bridge (antigravity-plugin / hermes-swarm-bridge) cannot be gated:
its ``bind_session`` RPC binds a session after it starts, so its tools must
exist at startup.  That makes tool names the only contract between the two
plugins — ours are ``hive_*``, the bridge keeps ``swarm_*``.  This gate reads
both manifests and fails if the two ``provides_tools`` lists intersect.

Usage:
    python scripts/check_tool_namespaces.py
    python scripts/check_tool_namespaces.py --ours A/plugin.yaml --theirs B/plugin.yaml

Exit codes:
    0  OK (disjoint, or bridge absent and ours all ``hive_*``)
    1  FAIL (colliding tool name, or a non-``hive_*`` tool of ours)
    2  FAIL (a manifest is missing) or DEPENDENCY_MISSING (PyYAML cannot be imported)
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import _prereq  # noqa: E402  (sibling preflight: typed exit 2, never a traceback)

try:
    import yaml  # type: ignore[import-not-found]
except ModuleNotFoundError:  # main() prints the typed dependency envelope
    yaml = None  # type: ignore[assignment]

HERMES_PLUGINS = Path(os.environ.get("HERMES_HOME") or (Path.home() / ".hermes")) / "plugins"
if not HERMES_PLUGINS.exists() and not os.environ.get("HERMES_HOME"):  # Windows layout
    local = os.environ.get("LOCALAPPDATA")
    if local:
        HERMES_PLUGINS = Path(local) / "hermes" / "plugins"

DEFAULT_OURS = HERMES_PLUGINS / "hermes-swarm" / "plugin.yaml"
# The bridge installs under either name (the repo is antigravity-hermes-bridge,
# the older package name was hermes-swarm-bridge): take whichever is present.
BRIDGE_DIRS = ("hermes-swarm-bridge", "antigravity-hermes-bridge")


def _bridge_manifest() -> Path:
    for name in BRIDGE_DIRS:
        path = HERMES_PLUGINS / name / "plugin.yaml"
        if path.is_file():
            return path
    return HERMES_PLUGINS / BRIDGE_DIRS[0] / "plugin.yaml"


DEFAULT_THEIRS = _bridge_manifest()


def provides_tools(manifest: Path) -> list[str]:
    data = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
    tools = data.get("provides_tools") or []
    return [str(t) for t in tools]


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--ours", type=Path, default=DEFAULT_OURS)
    ap.add_argument("--theirs", type=Path, default=None)
    args = ap.parse_args(argv)

    # A host without PyYAML gets the shared typed envelope (exit 2 / DEPENDENCY_MISSING)
    # instead of a ModuleNotFoundError traceback from this gate.
    if _prereq.require():
        return _prereq.EXIT_DEPENDENCY

    if not args.ours.is_file():
        print(f"FAIL missing manifest: {args.ours}", file=sys.stderr)
        return 2
    theirs_path = args.theirs or _bridge_manifest()
    if not theirs_path.is_file():
        if args.theirs is not None:
            print(f"FAIL missing manifest: {theirs_path}", file=sys.stderr)
            return 2
        ours = provides_tools(args.ours)
        bad = [tool for tool in ours if not tool.startswith("hive_")]
        print(f"{args.ours}:\n  {ours}")
        if bad:
            print(f"FAIL non-hive tool name(s) in ours: {bad}", file=sys.stderr)
            return 1
        print(f"SKIP bridge not installed; verified {len(ours)} hive_* tools are namespaced")
        return 0

    ours = provides_tools(args.ours)
    theirs = provides_tools(theirs_path)
    overlap = sorted(set(ours) & set(theirs))

    print(f"{args.ours}:\n  {ours}")
    print(f"{theirs_path}:\n  {theirs}")
    print(f"intersection: {overlap}")
    if overlap:
        print(f"FAIL {len(overlap)} colliding tool name(s)", file=sys.stderr)
        return 1
    print(f"OK disjoint — {len(ours)} + {len(theirs)} tools, 0 collisions")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
