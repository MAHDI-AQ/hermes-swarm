#!/usr/bin/env python3
"""Uninstall the Hermes Swarm plugin halves (wrapper around install.py --uninstall)."""

from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import install  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    extra = list(sys.argv[1:] if argv is None else argv)
    return install.main(["--uninstall", *extra])


if __name__ == "__main__":
    sys.exit(main())
