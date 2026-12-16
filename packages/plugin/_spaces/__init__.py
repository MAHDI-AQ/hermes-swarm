"""Wave 28.3: ``.swarm`` Project Architecture, 3-layer config cascade and Topic Spaces.

The package is intentionally imported lazily by callers; submodules
``resolver``, ``cascade``, ``watcher`` and ``packs`` are independent and
package/flat import safe via :mod:`._common`.
"""

from __future__ import annotations

__all__ = ["apprentice", "cascade", "packs", "resolver", "watcher", "wiki"]
