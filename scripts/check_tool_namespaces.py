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
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import yaml

HERMES_PLUGINS = Path.home() / ".hermes" / "plugins"
if not HERMES_PLUGINS.exists():  # Windows layout
    import os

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
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--ours", type=Path, default=DEFAULT_OURS)
    ap.add_argument("--theirs", type=Path, default=DEFAULT_THEIRS)
    args = ap.parse_args(argv)

    for path in (args.ours, args.theirs):
        if not path.is_file():
            print(f"FAIL missing manifest: {path}", file=sys.stderr)
            return 2

    ours = provides_tools(args.ours)
    theirs = provides_tools(args.theirs)
    overlap = sorted(set(ours) & set(theirs))

    print(f"{args.ours}:\n  {ours}")
    print(f"{args.theirs}:\n  {theirs}")
    print(f"intersection: {overlap}")
    if overlap:
        print(f"FAIL {len(overlap)} colliding tool name(s)", file=sys.stderr)
        return 1
    print(f"OK disjoint — {len(ours)} + {len(theirs)} tools, 0 collisions")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
